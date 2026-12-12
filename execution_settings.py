"""Machine-local resource policy. Never infer past engine settings from current preferences."""
import os
import time
from datetime import datetime
from threading import Lock
from typing import Literal

import psutil
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    cpu_percent: int = Field(default=50, ge=10, le=100)
    mode: Literal["normal", "continuous", "night"] = "normal"
    start: str = Field(default="22:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    end: str = Field(default="07:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    auto_exit: bool = False
    auto_report: bool = True

    @model_validator(mode="after")
    def distinct_times(self):
        if self.start == self.end:
            raise ValueError("야간 시작과 종료 시각을 다르게 선택하세요.")
        return self

    def allowed(self, now=None):
        if self.mode != "night":
            return True
        clock = (now or datetime.now()).strftime("%H:%M")
        if self.start < self.end:
            return self.start <= clock < self.end
        return clock >= self.start or clock < self.end

    def threads(self, count=None):
        return max(1, (count or available()) * self.cpu_percent // 100)


def available():
    try:
        return len(psutil.Process().cpu_affinity()) or 1
    except (AttributeError, OSError, psutil.Error):
        return os.cpu_count() or 1


class Usage:
    """Sample process-tree CPU deltas, normalized to available logical processors."""
    def __init__(self):
        self.lock = Lock()
        self.last = None
        self.times = {}
        self.value = {}

    def sample(self):
        with self.lock:
            now = time.monotonic()
            if self.last is not None and now - self.last < 1:
                return self.value
            current = {}
            memory = 0
            root = psutil.Process()
            try:
                processes = [root, *root.children(recursive=True)]
            except psutil.Error:
                processes = [root]
            for p in processes:
                try:
                    with p.oneshot():
                        cpu = p.cpu_times()
                        current[p.pid, p.create_time()] = cpu.user + cpu.system
                        memory += p.memory_info().rss
                except psutil.Error:
                    continue
            usage = None
            if self.last is not None:
                seconds = sum(max(0, t - self.times.get(key, t)) for key, t in current.items())
                usage = min(100, round(100 * seconds / (now - self.last) / available(), 1))
            self.last, self.times = now, current
            self.value = dict(cpu=usage, memory_mb=round(memory / 1048576, 1))
            return self.value
