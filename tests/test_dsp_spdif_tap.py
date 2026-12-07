"""CDJ_DSP_PCM_TAP / CDJ_DSP_SPDIF_TAP: compile cdj_c6727_audio.c against stub QEMU headers and
feed it frames the way the dMAX does (McASP number 1 = the DAC, 2 = the S/PDIF out)."""
from pathlib import Path
import shutil
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]

STUBS = {
    'qemu/osdep.h': r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdbool.h>
#include <stddef.h>
#include <inttypes.h>
#include <string.h>
#define ARRAY_SIZE(x) (sizeof(x) / sizeof((x)[0]))
#define container_of(ptr, type, member) ((type *)((char *)(ptr) - offsetof(type, member)))
''',
    'qemu/error-report.h': r'''
#include "qemu/osdep.h"
#define info_report(...) do { printf(__VA_ARGS__); printf("\n"); } while (0)
#define warn_report(...) do { printf(__VA_ARGS__); printf("\n"); } while (0)
''',
    'qemu/bswap.h': r'''
#include "qemu/osdep.h"
static inline void stw_le_p(void *p, uint16_t v) { ((uint8_t *)p)[0] = v; ((uint8_t *)p)[1] = v >> 8; }
static inline void stl_le_p(void *p, uint32_t v) { stw_le_p(p, v); stw_le_p((uint8_t *)p + 2, v >> 16); }
''',
    'system/system.h': '#include "qemu/osdep.h"\n',
    'qemu/timer.h': r'''
#include "qemu/osdep.h"
#define QEMU_CLOCK_VIRTUAL 1
static inline int64_t qemu_clock_get_ns(int type) { (void)type; return 0; }
typedef struct Notifier { void (*notify)(struct Notifier *, void *); } Notifier;
extern Notifier *exit_notifiers[4];
extern int n_exit_notifiers;
static inline void qemu_add_exit_notifier(Notifier *n) { exit_notifiers[n_exit_notifiers++] = n; }
''',
    'cdj_loop_mute.h': 'typedef struct CdjLoopMuteCfg { int period, replay, lag_min, lag_max; } CdjLoopMuteCfg;\n',
    'cdj_host_audio.h': r'''
#include "qemu/osdep.h"
#include "cdj_loop_mute.h"
typedef struct CdjHostAudio CdjHostAudio;
typedef struct CdjHostAudioCfg {
    const char *env, *card, *voice, *label, *source;
    CdjLoopMuteCfg loop;
    bool (*held)(void);
} CdjHostAudioCfg;
static inline CdjHostAudio *cdj_host_audio_open(const CdjHostAudioCfg *c) { (void)c; return NULL; }
static inline void cdj_host_audio_put(CdjHostAudio *a, int16_t l, int16_t r) { (void)a; (void)l; (void)r; }
''',
    'cdj_c6727.h': '',
}

DRIVER = r'''
#include "qemu/osdep.h"
#include "qemu/timer.h"
#include "cdj_c6727_audio.h"
Notifier *exit_notifiers[4];
int n_exit_notifiers;

int main(void)
{
    cdj_dsp_audio_arm();
    /* The same frame count on both McASPs, different samples: DAC 0x11110000 / 0x22220000,
     * S/PDIF 0x33330000 / 0x44440000 (left-aligned 24-bit words, the tap keeps the top 16 bit). */
    for (int i = 0; i < 50000; i++) {
        cdj_dsp_audio_frame(1, 0x11110000u + i * 0x10000u, 0x22220000u);
        cdj_dsp_audio_frame(2, 0x33330000u, 0x44440000u + i * 0x10000u);
    }
    for (int i = 0; i < n_exit_notifiers; i++) {
        exit_notifiers[i]->notify(exit_notifiers[i], NULL);
    }
    return 0;
}
'''


def wav_frames(path):
    data = path.read_bytes()
    assert data[:4] == b'RIFF' and data[8:16] == b'WAVEfmt '
    assert struct.unpack_from('<HHIIHH', data, 20) == (1, 2, 44100, 176400, 4, 16)
    size = struct.unpack_from('<I', data, 40)[0]
    assert size == len(data) - 44
    return [struct.unpack_from('<hh', data, 44 + 4 * i) for i in range(size // 4)]


def build(tmp_path):
    cc = shutil.which('cc')
    if not cc:
        pytest.skip('requires C compiler')
    for name, text in STUBS.items():
        p = tmp_path / 'stub' / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    (tmp_path / 'driver.c').write_text(DRIVER)
    for name in ('cdj_c6727_audio.c', 'cdj_c6727_audio.h'):   # next to the stubs: a quoted include looks beside the includer first
        shutil.copy(ROOT / 'emulator/qemu' / name, tmp_path / 'stub' / name)
    binary = tmp_path / 'tap'
    subprocess.run([cc, '-std=gnu11', '-O1', '-Wall', '-I', str(tmp_path / 'stub'),
                    str(tmp_path / 'driver.c'), str(tmp_path / 'stub/cdj_c6727_audio.c'),
                    '-o', str(binary)], check=True)
    return binary


def run(binary, env):
    return subprocess.run([str(binary)], capture_output=True, text=True, timeout=60, env=env)


def test_both_taps(tmp_path):
    binary = build(tmp_path)
    dac, spdif = tmp_path / 'dac.wav', tmp_path / 'spdif.wav'
    r = run(binary, {'CDJ_DSP_PCM_TAP': str(dac), 'CDJ_DSP_SPDIF_TAP': str(spdif)})
    assert r.returncode == 0, r.stdout + r.stderr
    d, s = wav_frames(dac), wav_frames(spdif)
    assert len(d) == len(s) == 50000
    assert d[0] == (0x1111, 0x2222) and d[4000] == (0x1111 + 4000, 0x2222)
    assert s[0] == (0x3333, 0x4444) and s[4000] == (0x3333, 0x4444 + 4000)
    assert 'PCM tap closed, 50000 frames' in r.stdout and 'S/PDIF tap closed, 50000 frames' in r.stdout


def test_spdif_only_and_off_by_default(tmp_path):
    binary = build(tmp_path)
    spdif = tmp_path / 'spdif.wav'
    r = run(binary, {'CDJ_DSP_SPDIF_TAP': str(spdif)})
    assert r.returncode == 0
    assert len(wav_frames(spdif)) == 50000 and 'PCM tap' not in r.stdout
    r = run(binary, {})                       # nothing set: no tap, no file
    assert r.returncode == 0 and 'tap' not in r.stdout
