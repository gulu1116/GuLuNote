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
        with Image.open(sys.argv[1]) as image:
            image.thumbnail((1024, 1024))
            image.convert("RGB").save(sys.argv[2], "PNG")
    except Exception:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
