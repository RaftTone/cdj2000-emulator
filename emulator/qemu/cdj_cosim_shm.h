/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * The co-simulation wire (cdj2000_cosim.c) in memory both boards share.
 *
 * Each board says how far its guest time has got some 20 000 times a guest
 * second.  Over the socket every one of those is a system call on both sides
 * and, for the board that waits, a wake-up; that was most of a run's wall
 * time.  Here a time is a store the other board reads, a frame goes through
 * a ring, and the socket only wakes a board that has gone to sleep (one byte,
 * no meaning) and says when the other one is gone.  What is said, and at what
 * guest time, is the same as on the socket.
 *
 * MAIN makes the file (CDJ_COSIM_SHM=<path>), the GUI maps it
 * (BFIN_COSIM_SHM=<path>) and says so in its HELLO.  The GNU sim carries a
 * copy of this header (patches/20-*); tests/test_cosim_shm.py keeps them equal.
 */
#ifndef CDJ_COSIM_SHM_H
#define CDJ_COSIM_SHM_H

#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#define CDJ_COSIM_SHM_MAGIC 0x3153434a44434dull
#define CDJ_COSIM_SPIN_US   20                  /* a sleep and a wake-up cost about as much */
#define CDJ_COSIM_SHM_RING  (1u << 20)          /* bytes, a power of two */

/* What one board writes and the other reads. */
typedef struct {
    _Alignas(128) _Atomic int64_t promise;      /* sends nothing before this */
    _Atomic int64_t time;
    _Alignas(128) _Atomic int64_t wake_at;      /* asleep until the other's promise is this; INT64_MAX: awake */
    _Alignas(128) _Atomic uint64_t head;        /* bytes put into @ring */
    _Alignas(128) _Atomic uint64_t tail;        /* bytes the other board took */
    uint8_t ring[CDJ_COSIM_SHM_RING];
} CdjCosimSide;

typedef struct {
    _Atomic uint64_t magic;
    CdjCosimSide side[2];                       /* 0 MAIN, 1 the GUI */
} CdjCosimShm;

static inline CdjCosimShm *cdj_cosim_shm_map(const char *path, bool create)
{
    int fd = open(path, create ? O_RDWR | O_CREAT | O_TRUNC : O_RDWR, 0600);
    CdjCosimShm *shm;

    if (fd < 0 || (create && ftruncate(fd, sizeof(*shm)) < 0)) {
        if (fd >= 0) {
            close(fd);
        }
        return NULL;
    }
    shm = mmap(NULL, sizeof(*shm), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (shm == MAP_FAILED) {
        return NULL;
    }
    if (create) {
        atomic_store(&shm->side[0].wake_at, INT64_MAX);
        atomic_store(&shm->side[1].wake_at, INT64_MAX);
        atomic_store(&shm->magic, CDJ_COSIM_SHM_MAGIC);
    } else if (atomic_load(&shm->magic) != CDJ_COSIM_SHM_MAGIC) {
        munmap(shm, sizeof(*shm));
        return NULL;
    }
    return shm;
}

/* False when the ring has no room: the other board takes frames all the time
   (a frame is a few hundred bytes, some 700 a guest second), so it is gone. */
static inline bool cdj_cosim_shm_put(CdjCosimSide *me, const void *data, uint32_t len)
{
    uint64_t head = atomic_load_explicit(&me->head, memory_order_relaxed);
    const uint8_t *from = data;

    if (head + len - atomic_load_explicit(&me->tail, memory_order_acquire) > CDJ_COSIM_SHM_RING) {
        return false;
    }
    for (uint32_t i = 0; i < len; i++) {
        me->ring[(head + i) % CDJ_COSIM_SHM_RING] = from[i];
    }
    atomic_store_explicit(&me->head, head + len, memory_order_release);
    return true;
}

/* Read the other board's promise before this: a frame is in the ring before
   the promise that passes its time. */
static inline size_t cdj_cosim_shm_get(CdjCosimSide *other, uint8_t *to, size_t room)
{
    uint64_t tail = atomic_load_explicit(&other->tail, memory_order_relaxed);
    uint64_t have = atomic_load_explicit(&other->head, memory_order_acquire) - tail;

    if (have > room) {
        have = room;
    }
    for (uint64_t i = 0; i < have; i++) {
        to[i] = other->ring[(tail + i) % CDJ_COSIM_SHM_RING];
    }
    atomic_store_explicit(&other->tail, tail + have, memory_order_release);
    return have;
}

/* This board's time and promise; wakes the other one if it sleeps for them. */
static inline void cdj_cosim_shm_tell(CdjCosimShm *shm, int me, int fd, int64_t now, int64_t promise)
{
    int64_t at;

    atomic_store_explicit(&shm->side[me].time, now, memory_order_relaxed);
    atomic_store(&shm->side[me].promise, promise);
    at = atomic_load(&shm->side[!me].wake_at);
    if (promise >= at && atomic_compare_exchange_strong(&shm->side[!me].wake_at, &at, INT64_MAX)) {
        send(fd, "", 1, 0);
    }
}

/*
 * Wait until the other board promises past @until (what lets this one go on).
 * It is looked at for @spin_ns first: the other board is usually microseconds
 * away.  A sleeper asks to be woken at @enough, further on, so it does not
 * wake for every small step.  That cannot lock up: the board that is behind
 * never waits, and @enough is not past the sleeper's own time.
 * 1 go on, 0 nothing for a second, -1 the other board is gone.
 */
static inline int cdj_cosim_shm_wait(CdjCosimShm *shm, int me, int fd, int64_t until, int64_t enough,
                                     int64_t spin_ns)
{
    CdjCosimSide *mine = &shm->side[me], *other = &shm->side[!me];
    struct pollfd wait = { .fd = fd, .events = POLLIN };
    struct timespec t;
    int64_t end = 0;
    char junk[64];
    ssize_t got;
    int i;

    while (spin_ns) {
        for (i = 0; i < 64; i++) {
            if (atomic_load_explicit(&other->promise, memory_order_acquire) > until) {
                return 1;
            }
#if defined(__aarch64__)
            __asm__ volatile("isb");
#elif defined(__x86_64__)
            __asm__ volatile("pause");
#endif
        }
        clock_gettime(CLOCK_MONOTONIC, &t);
        if (!end) {
            end = t.tv_sec * 1000000000ll + t.tv_nsec + spin_ns;
        } else if (t.tv_sec * 1000000000ll + t.tv_nsec >= end) {
            break;
        }
    }
    atomic_store(&mine->wake_at, enough);
    i = 1;
    if (atomic_load(&other->promise) < enough) {
        i = poll(&wait, 1, 1000);
    }
    atomic_store(&mine->wake_at, INT64_MAX);
    while ((got = recv(fd, junk, sizeof(junk), MSG_DONTWAIT)) > 0) {
    }
    if (got == 0 || (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR)) {
        return -1;
    }
    return atomic_load(&other->promise) > until ? 1 : i == 0 ? 0 : 1;
}

#endif
