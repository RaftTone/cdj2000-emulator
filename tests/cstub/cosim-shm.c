/* SPDX-License-Identifier: GPL-2.0-or-later */
/* emulator/qemu/cdj_cosim_shm.h: two boards in conservative lock-step, each in
 * its own process. Every frame must be there when its time comes, in order,
 * whatever the two hosts' schedules; nobody may sleep for good; and a board
 * that goes away must be noticed. tests/test_cosim_shm.py. */
#include <assert.h>
#include <stdlib.h>
#include <sys/wait.h>
#include "cdj_cosim_shm.h"

#define Q 100                           /* the link's latency */
#define END 300000

typedef struct { int64_t t; uint32_t n; uint8_t pad[180]; } Frame;

/* The guest times board @who sends at: known to both. */
static int64_t next_send(int who, int64_t t)
{
    return t + 1 + (t * 7919 + who * 31) % 700;
}

static void board(CdjCosimShm *shm, int me, int fd, int64_t spin_ns)
{
    CdjCosimSide *other = &shm->side[!me];
    int64_t mine = next_send(me, 0), theirs = next_send(!me, 0), reported = 0;
    static uint8_t in[1 << 16];
    size_t in_len = 0;
    uint32_t sent = 0, taken = 0;

    alarm(60);                          /* asleep for good */
    for (int64_t now = 0; now < END; now += 1 + rand() % 40) {
        int64_t promise;

        for (; mine <= now; mine = next_send(me, mine)) {
            Frame f = { .t = mine, .n = sent++ };

            assert(cdj_cosim_shm_put(&shm->side[me], &f, sizeof(f)));
        }
        promise = atomic_load(&other->promise);
        while (now >= promise + Q) {
            cdj_cosim_shm_tell(shm, me, fd, now, now);
            reported = now;
            assert(cdj_cosim_shm_wait(shm, me, fd, now - Q, now - Q / 2, spin_ns) >= 0);
            promise = atomic_load(&other->promise);
        }
        in_len += cdj_cosim_shm_get(other, in + in_len, sizeof(in) - in_len);
        for (; theirs + Q <= now; theirs = next_send(!me, theirs)) {
            Frame f;

            assert(in_len >= sizeof(f));        /* due, so it is here */
            memcpy(&f, in, sizeof(f));
            assert(f.t == theirs && f.n == taken++);
            memmove(in, in + sizeof(f), in_len -= sizeof(f));
        }
        if (now - reported >= Q / 2) {
            cdj_cosim_shm_tell(shm, me, fd, now, now);
            reported = now;
        }
    }
    cdj_cosim_shm_tell(shm, me, fd, END, 2 * END);
    assert(taken > 700 && sent > 700);
}

int main(int argc, char **argv)
{
    static const int64_t spin[] = { 0, 20000 };

    assert(argc == 2 && !cdj_cosim_shm_map("/nonexistent/x", false));
    for (unsigned i = 0; i < 2; i++) {
        CdjCosimShm *shm = cdj_cosim_shm_map(argv[1], true), *theirs;
        int fd[2], status;
        pid_t pid;

        assert(shm && !socketpair(AF_UNIX, SOCK_STREAM, 0, fd));
        if (!(pid = fork())) {
            close(fd[0]);
            srand(2);
            theirs = cdj_cosim_shm_map(argv[1], false);
            assert(theirs);
            board(theirs, 1, fd[1], spin[i]);
            _exit(0);
        }
        close(fd[1]);
        srand(1);
        board(shm, 0, fd[0], spin[i]);
        assert(waitpid(pid, &status, 0) == pid && status == 0);
        /* Its promise stays, but nothing comes after it: gone. */
        assert(cdj_cosim_shm_wait(shm, 0, fd[0], INT64_MAX, 2 * END, 0) == -1);
        /* A ring nobody empties fills up and says so. */
        while (cdj_cosim_shm_put(&shm->side[0], argv, sizeof(*argv))) {
        }
        assert(atomic_load(&shm->side[0].head) - atomic_load(&shm->side[0].tail) == CDJ_COSIM_SHM_RING);
        munmap(shm, sizeof(*shm));
        close(fd[0]);
    }
    return 0;
}
