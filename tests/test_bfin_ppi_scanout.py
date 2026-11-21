"""Check the display scan-out helpers of the patched simulator (BFIN_PPI_SCANOUT).

The two helpers are taken from the prepared dv-bfin_dma.c and compiled into a
harness, so the test checks the code that runs, not a copy of it.
"""

from pathlib import Path
import re
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "build/gdb-17.2/sim/bfin/dv-bfin_dma.c"


def _function(text: str, name: str) -> str:
    match = re.search(r"static unsigned\n" + re.escape(name) + r" \(.*?\n\}\n", text, re.S)
    assert match, f"{name} is missing from {SOURCE}"
    return match.group(0)


def test_scanout_rows_and_torn_rows(tmp_path: Path) -> None:
    compiler = shutil.which("cc")
    if not SOURCE.is_file() or not compiler:
        pytest.skip("requires the patched Blackfin simulator source and a C compiler")
    text = SOURCE.read_text()
    harness = tmp_path / "scanout.c"
    harness.write_text(
        "#include <assert.h>\n#include <string.h>\ntypedef unsigned char bu8;\n"
        + _function(text, "bfin_dma_scan_line_ticks")
        + _function(text, "bfin_dma_scan_changed_rows")
        + r"""
int main(void)
{
    /* A 60 Hz frame at 400 MHz over the 255 rows of the CDJ-2000 panel and the
       260 of the other panel revision: every row but the last gets the same
       share, and the rows add up to exactly one frame period. */
    static const unsigned lines[] = {255, 260, 1, 7};
    for (unsigned k = 0; k < sizeof lines / sizeof lines[0]; ++k) {
        unsigned frame = 400000000u / 60, sum = 0;
        for (unsigned row = 0; row + 1 < lines[k]; ++row) {
            unsigned d = bfin_dma_scan_line_ticks(frame, lines[k], 0);
            assert(d == frame / lines[k]);
            sum += d;
        }
        sum += bfin_dma_scan_line_ticks(frame, lines[k], 1);
        assert(sum == frame);
    }
    /* Never a zero delay, which would stop the clock: no rows, a tiny frame. */
    assert(bfin_dma_scan_line_ticks(100, 0, 0) == 100);
    assert(bfin_dma_scan_line_ticks(3, 255, 0) == 1);
    assert(bfin_dma_scan_line_ticks(3, 255, 1) == 1);

    /* Rows written after their scan are counted, with the outermost two. */
    bu8 scanned[4 * 3], now[4 * 3];
    unsigned first = 99, last = 99;
    memset(scanned, 0x11, sizeof scanned);
    memcpy(now, scanned, sizeof now);
    assert(bfin_dma_scan_changed_rows(scanned, now, 3, 4, &first, &last) == 0);
    assert(first == 99 && last == 99);
    now[1 * 3 + 2] = 0x22;
    now[3 * 3 + 0] = 0x33;
    assert(bfin_dma_scan_changed_rows(scanned, now, 3, 4, &first, &last) == 2);
    assert(first == 1 && last == 3);
    return 0;
}
"""
    )
    executable = tmp_path / "scanout"
    subprocess.run([compiler, "-std=c99", "-Wall", "-Wextra", "-Werror", str(harness),
                    "-o", str(executable)], check=True)
    subprocess.run([str(executable)], check=True)
