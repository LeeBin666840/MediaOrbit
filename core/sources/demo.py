"""
core.sources.demo
示例源（参考实现）。用 PIL 本地生成占位图，无需浏览器/网络。

双重目的：
  1) 让骨架立刻可跑可验证（不依赖任何平台风控/登录/网络）；
  2) 作为 b站/快手/抖音 后续抄写的模板 —— 照此结构实现 run(ctx) 即可。
"""
import os
import time
import hashlib
from io import BytesIO
from PIL import Image, ImageDraw

from core.base import AbstractCrawler, CrawlerContext, PlatformCapabilities
from core.registry import register
from core.indexing import index_files


@register
class DemoCrawler(AbstractCrawler):
    platform = "demo"
    display_name = "Demo"
    needs_browser = False
    capabilities = PlatformCapabilities(input_placeholder="每行输入一个测试关键词")

    def run(self, ctx: CrawlerContext) -> int:
        ctx.emit_log("INFO", f"========== [demo] 开始生成: {ctx.keyword} (上限 {ctx.max_items} 张) ==========")
        os.makedirs(ctx.output_dir, exist_ok=True)
        count = 0
        for i in range(1, ctx.max_items + 1):
            # 生成一张纯色 + 文字的占位图
            img = Image.new("RGB", (800, 600), color=self._color(i))
            draw = ImageDraw.Draw(img)
            draw.text((20, 280), f"{ctx.keyword} #{i}", fill=(255, 255, 255))

            buf = BytesIO()
            img.save(buf, format="PNG")

            source_id = hashlib.md5(f"{ctx.keyword}:{i}".encode()).hexdigest()[:16]
            filename = f"{i:03d}_{source_id}.png"
            # 直接写文件(与 ins/tiktok 一致:爬虫自治落盘,事后由 index_files 补索引)
            with open(os.path.join(ctx.output_dir, filename), "wb") as f:
                f.write(buf.getvalue())
            count += 1
            ctx.emit_log("INFO", f"  生成 {filename} ({count}/{ctx.max_items})")

            time.sleep(0.05)  # 略带节奏，便于观察 SSE 日志滚动

        # 补统一索引,供展示页/导出/下载
        index_files(self.platform, ctx.output_dir, f"{self.platform}/{os.path.basename(ctx.output_dir)}",
                    ctx.task_id, ctx.keyword, ctx.emit_log)
        ctx.emit_log("INFO", f"========== [demo] 完成: {ctx.keyword} 共 {count} 张 ==========")
        return count

    @staticmethod
    def _color(i: int) -> tuple:
        palette = [(70, 130, 180), (60, 179, 113), (205, 92, 92),
                   (138, 43, 226), (210, 105, 30)]
        return palette[i % len(palette)]
