# -*- coding: utf-8 -*-
import logging
import os
import threading
from logging.handlers import TimedRotatingFileHandler
from datetime import datetime
from pathlib import Path

LOG_DIRECTORY = str(Path(__file__).resolve().parents[1] / "output" / "logs")

class MediaOrbitLogger:
    _formatter = logging.Formatter('%(asctime)s - [%(threadName)s] [%(name)s] %(levelname)s - %(message)s')
    _file_handler = None
    _console_handler = None
    _lock = threading.Lock()

    @classmethod
    def _create_file_handler(cls, log_directory=LOG_DIRECTORY, level=logging.INFO):
        with cls._lock:
            if cls._file_handler is None:
                # 确保日志目录存在
                if not os.path.exists(log_directory):
                    os.makedirs(log_directory)

                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                log_file = f"info_{timestamp}.log"
                # 创建文件处理器
                cls._file_handler = TimedRotatingFileHandler(
                    filename=os.path.join(log_directory, log_file),
                    encoding='utf-8',
                    when="midnight",
                    interval=1,
                    backupCount=15  # 保留最近15天的日志文件
                )
                cls._file_handler.suffix = "%Y%m%d"  # 设置日志文件的后缀格式
                cls._file_handler.setLevel(level)
                cls._file_handler.setFormatter(cls._formatter)
        return cls._file_handler

    @classmethod
    def _create_console_handler(cls, level=logging.INFO):
        with cls._lock:
            if cls._console_handler is None:
                # 创建控制台处理器
                cls._console_handler = logging.StreamHandler()
                cls._console_handler.setLevel(level)
                cls._console_handler.setFormatter(cls._formatter)
        return cls._console_handler

    @classmethod
    def get_logger(cls, name, level=logging.INFO, log_directory=LOG_DIRECTORY):
        # 创建日志记录器
        logger = logging.getLogger(name)
        if not logger.handlers:
            # 设置最低日志级别
            logger.setLevel(level)

            # 创建文件处理器和控制台处理器并添加到日志记录器
            logger.addHandler(cls._create_file_handler(log_directory, level))
            logger.addHandler(cls._create_console_handler(level))

        return logger
