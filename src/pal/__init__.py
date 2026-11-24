import os

# Never take HDF5 file locks: files may still be arriving over rsync, and a
# reader holding a lock can interfere with the transfer.
os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")

__version__ = "0.1.0"
