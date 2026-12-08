"""
core.sinks
存储策略。当前只实现 FolderSink（写文件 + 追加 JSONL 索引）。
策略工厂的扩展点（json/oss 等后端）留着，需要时再加，不搞 ceremony。

本地媒体索引使用独立 JSONL 记录，不依赖外部上传器或业务后台。

爬虫构造 record 时提供：
  source / sourceId / sourceUrl / title / width / height / task_id / keyword / ts
  filename        : 文件名（不含目录）
  _content        : 二进制内容；为 None 表示爬虫已自行写好文件，sink 只记 JSONL
sink 补充：localPath（绝对路径）/ previewUrl（/outputs/... 相对 URL）
"""
import os
import json
import threading
from typing import Set
from core.base import AbstractSink


class FolderSink(AbstractSink):
    """写文件到 file_dir，并往 index_path 追加 JSONL 记录。"""

    def __init__(self, platform: str, file_dir: str, index_path: str, web_dir: str):
        """
        :param platform:  平台标识
        :param file_dir:  文件落盘目录（绝对路径）
        :param index_path: 平台级 JSONL 索引路径（绝对路径，跨关键词聚合，供展示页读）
        :param web_dir:   相对 output 根的目录（如 "demo/春夏穿搭"），用于拼 previewUrl
        """
        self.platform = platform
        self.file_dir = file_dir
        self.index_path = index_path
        self.web_dir = web_dir
        os.makedirs(self.file_dir, exist_ok=True)
        os.makedirs(os.path.dirname(self.index_path), exist_ok=True)
        self._seen: Set[str] = set()
        self._lock = threading.Lock()

    def save(self, record: dict) -> bool:
        source_id = record.get("sourceId")
        if not source_id:
            return False

        # 当前 sink 实例内去重；跨任务记录由各采集器/内容仓库处理。
        with self._lock:
            if source_id in self._seen:
                return False
            self._seen.add(source_id)

        # 1) 写二进制文件（若有 _content）；否则假定爬虫已自行写好
        content = record.pop("_content", None)
        filename = record.pop("filename", None)
        if filename:
            fpath = os.path.join(self.file_dir, filename)
            if content is not None:
                os.makedirs(self.file_dir, exist_ok=True)
                with open(fpath, "wb") as f:
                    f.write(content)
            record["localPath"] = fpath
            record["previewUrl"] = "/outputs/" + self.web_dir + "/" + filename

        # 2) 追加 JSONL 索引
        with self._lock:
            with open(self.index_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
        from common.record_events import record_saved
        record_saved("file", record)
        return True
