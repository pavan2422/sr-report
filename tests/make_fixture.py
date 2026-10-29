"""Kept for backwards compatibility: the generator lives in srlab/demo.py."""
from srlab.demo import gen  # noqa: F401

if __name__ == "__main__":
    import sys
    gen(sys.argv[1] if len(sys.argv) > 1 else "tests/fixture.csv")
