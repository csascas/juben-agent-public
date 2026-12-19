"""Test package initializer: isolate debug/usage logs so unit tests never pollute production logs."""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile

from deepseek_app import api_log

_TEST_LOG_DIR = tempfile.mkdtemp(prefix="juben_test_logs_")
api_log.configure_log_paths(
    debug_log_path=os.path.join(_TEST_LOG_DIR, "api_requests.log"),
    usage_log_path=os.path.join(_TEST_LOG_DIR, "api_usage.log"),
)


def _cleanup_test_logs() -> None:
    try:
        api_log.configure_log_paths(
            debug_log_path=os.path.join(_TEST_LOG_DIR, "api_requests.log"),
            usage_log_path=os.path.join(_TEST_LOG_DIR, "api_usage.log"),
        )
    except Exception:
        pass
    shutil.rmtree(_TEST_LOG_DIR, ignore_errors=True)


atexit.register(_cleanup_test_logs)
