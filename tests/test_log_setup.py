"""Logging goes to the console, the main log and the errors log."""

import logging

from classes import log_setup


def test_logs_go_to_the_right_files(tmp_path, monkeypatch):
    main_log, error_log = tmp_path / "main.log", tmp_path / "errors.log"
    monkeypatch.setattr(log_setup, "LOG_FOLDER", tmp_path)
    monkeypatch.setattr(log_setup, "MAIN_LOG_PATH", main_log)
    monkeypatch.setattr(log_setup, "ERROR_LOG_PATH", error_log)
    log_setup.setup_logging("INFO")
    try:
        log = logging.getLogger("test")
        log.debug("hidden detail")
        log.info("NOVA sent a message")
        log.warning("something odd")
        logging.getLogger("lmstudio").warning("Received unhandled message {} for already closed channel")
        log_setup.set_log_level("DEBUG")
        log.debug("now visible")
        for handler in logging.getLogger().handlers:
            handler.flush()
        main, errors = main_log.read_text(encoding="utf-8"), error_log.read_text(encoding="utf-8")
        assert "NOVA sent a message" in main and "something odd" in main and "now visible" in main
        assert "hidden detail" not in main and "already closed channel" not in main
        assert "something odd" in errors and "NOVA sent a message" not in errors
    finally:
        for handler in list(logging.getLogger().handlers):
            handler.close()
            logging.getLogger().removeHandler(handler)


def test_level_number():
    assert log_setup.level_number("debug") == logging.DEBUG
    assert log_setup.level_number("nonsense") == logging.INFO
