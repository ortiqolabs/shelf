"""Plain-assert checks for Range parsing. Run: python3 tests/test_ranges.py"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app  # noqa: E402


def test_parse_range():
    size = 1000
    assert app.parse_range(None, size) == (0, 999, 200)
    assert app.parse_range("bytes=0-99", size) == (0, 99, 206)
    assert app.parse_range("bytes=100-", size) == (100, 999, 206)
    assert app.parse_range("bytes=-100", size) == (900, 999, 206)
    assert app.parse_range("bytes=0-9999", size) == (0, 999, 206)
    assert app.parse_range("bytes=999-999", size) == (999, 999, 206)
    assert app.parse_range("bytes=1000-", size)[2] == 416
    assert app.parse_range("bytes=900-800", size)[2] == 416
    assert app.parse_range("bytes=abc-def", size) == (0, 999, 200)
    assert app.parse_range("bytes=-0", size) == (0, 999, 200)
    assert app.parse_range("bytes=0-1, 5-6", size) == (0, 1, 206)


def main():
    test_parse_range()
    print("range rules ok")


def test_file_iter_crosses_chunks_exactly(tmp_path):
    import asyncio
    data = os.urandom(10_000)
    path = tmp_path / "f.bin"
    path.write_bytes(data)

    async def collect(start, length, close_early=False):
        out = b""
        gen = app.file_iter(str(path), start, length, chunk=1024)
        async for part in gen:
            out += part
            if close_early:
                await gen.aclose()
                break
        return out

    assert asyncio.run(collect(0, 10_000)) == data
    assert asyncio.run(collect(1000, 3333)) == data[1000:4333]
    assert asyncio.run(collect(9_999, 1)) == data[9_999:]
    assert asyncio.run(collect(0, 10_000, close_early=True)) == data[:1024]
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(20):
        asyncio.run(collect(0, 10_000, close_early=True))
    assert len(os.listdir("/proc/self/fd")) <= before + 1  # no fd leak on early close


if __name__ == "__main__":
    main()
