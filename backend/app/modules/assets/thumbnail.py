"""Resource-limited image decoding in a disposable process."""

import resource
import sys
import warnings


def main():
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024**2, 512 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))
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
