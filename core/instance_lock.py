from __future__ import annotations
import os
from pathlib import Path

class InstanceLock:
    """Advisory OS lock preventing a second scheduler process on this machine."""
    def __init__(self,path="data/application.lock"):
        self.path=Path(path);self.handle=None
    def acquire(self):
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.handle=open(self.path,"a+b")
        self.handle.seek(0,os.SEEK_END)
        if self.handle.tell()==0:self.handle.write(b"0");self.handle.flush()
        self.handle.seek(0)
        try:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            return True
        except (OSError,BlockingIOError):
            self.handle.close();self.handle=None
            return False
    def release(self):
        if not self.handle:return
        try:
            if os.name=="nt":
                import msvcrt
                self.handle.seek(0);msvcrt.locking(self.handle.fileno(),msvcrt.LK_UNLCK,1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(),fcntl.LOCK_UN)
        finally:self.handle.close();self.handle=None
