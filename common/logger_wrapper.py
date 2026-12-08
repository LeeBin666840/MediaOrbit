import functools
import time

from common.logger import MediaOrbitLogger

log = MediaOrbitLogger.get_logger(__name__)

def measure_time(func):
    """
    一个装饰器，用于测量函数执行时间并将结果记录到日志中。

    :param func: 被装饰的函数
    :return: 装饰后的函数
    """
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        start_time = time.time()  # 记录开始时间
        result = func(*args, **kwargs)  # 执行函数
        end_time = time.time()  # 记录结束时间
        elapsed_time = end_time - start_time  # 计算执行时间
        log.info(f"方法 `{func.__name__}` 执行时间: {elapsed_time:.4f} 秒")
        return result

    return wrapper
