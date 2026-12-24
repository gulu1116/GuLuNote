"""Resource-limited image decoding in a disposable process."""

from app.platform.processes import posix_limits
import sys
import warnings


def main():
    posix_limits(cpu_seconds=10)
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = 40_000_000
    warnings.simplefilter("error", Image.DecompressionBombWarning)
    try:
        # 作业使用父进程已验真的私有文件。保留打包自检的直接文件入口。
        source = sys.stdin.buffer if sys.argv[1] == "-" else sys.argv[1]
        with Image.open(source) as image:
            image.thumbnail((1024, 1024))
            image.convert("RGB").save(sys.argv[2], "PNG")
    except Exception:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
