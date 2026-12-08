# -*- coding: utf-8 -*-


class Singleton(type):
    """单例元类，确保一个类只有一个实例。"""

    _inst = {}

    def __call__(cls, *args, **kwargs):
        if cls not in cls._inst:
            cls._inst[cls] = super(Singleton, cls).__call__(*args)
        return cls._inst[cls]


def with_metaclass(meta, *bases):
    """辅助函数，用于在类定义中使用元类，使代码兼容 Python 2 和 3。"""

    class MetaClass(meta):
        def __new__(cls, name, this_bases, d):
            return meta(name, bases, d)

    return type.__new__(MetaClass, 'temporary_class', (), {})
