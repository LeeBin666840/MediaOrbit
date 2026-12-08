"""抖音评论数据分析：词云、IP 属地分布、词频统计、点赞与时间维度分析。

目录约定（与 抖音评论爬取.py 对应）:
    评论数据/{modal_id}_{视频标题}/抖音评论_{modal_id}.xlsx     # 爬虫产出
    评论数据/{modal_id}_{视频标题}/分析结果/...                 # 本脚本产出（每个视频一套）
    评论数据/_汇总分析/...                                      # --merge 时所有视频合并分析

用法:
    python 评论分析.py                     # 逐个视频分析（含根目录下旧版 抖音评论_*.xlsx）
    python 评论分析.py 某个文件.xlsx        # 只分析指定文件
    python 评论分析.py --merge             # 所有视频合并成一份分析
    python 评论分析.py --topn 100          # 词云取前 100 个词
    python 评论分析.py --shape heart       # 词云形状 rect / circle / heart
    python 评论分析.py --no-weight         # 词云不按点赞加权
"""
import argparse
import glob
import math
import os
import re
from collections import Counter

import jieba
import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from wordcloud import WordCloud

matplotlib.use("Agg")
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FONT_PATH = r"C:\Windows\Fonts\msyh.ttc"
DATA_DIR = os.path.join(BASE_DIR, "评论数据")
MERGE_DIR = os.path.join(DATA_DIR, "_汇总分析")

STOPWORDS = set("""
的 了 是 我 你 他 她 它 们 这 那 就 都 也 还 在 有 和 与 跟 啊 吧 吗 呢 呀 哦 嗯 哈 嘛 呗
不 没 很 太 更 最 又 再 才 只 把 被 给 让 对 从 到 说 看 想 觉得 一个 什么 怎么 为什么
这个 那个 这样 那样 自己 大家 我们 你们 他们 真的 就是 不是 可以 没有 因为 所以 但是
如果 已经 一下 一样 一直 现在 时候 感觉 知道 出来 起来 上去 下来 东西 里面 外面 其实
评论 回复 内容 视频 作者 抖音 哈哈 哈哈哈 哈哈哈哈 笑死 表情 手动 狗头
""".split())

NOISE_WORDS = {"nan", "null", "none", "true", "false", "http", "https"}

EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\U0000FE00-\U0000FE0F]"
)
TAG_RE = re.compile(r"\[[^\[\]]{1,8}\]")          # 抖音表情占位 [泣不成声]
URL_RE = re.compile(r"https?://\S+|www\.\S+")
AT_RE = re.compile(r"@\S+")
NOISE_RE = re.compile(r"[\s\d\W_]+", re.UNICODE)


def clean_text(text: str) -> str:
    text = str(text)
    text = TAG_RE.sub(" ", text)
    text = URL_RE.sub(" ", text)
    text = AT_RE.sub(" ", text)
    text = EMOJI_RE.sub(" ", text)
    return text.strip()


def load(files):
    frames = []
    for f in files:
        df = pd.read_excel(f)
        df["来源文件"] = os.path.basename(f)
        frames.append(df)
    data = pd.concat(frames, ignore_index=True)
    data.columns = [str(c).strip() for c in data.columns]
    for col in ("类型", "昵称", "ip属地", "评论", "评论时间", "点赞数", "视频id", "视频标题"):
        if col not in data.columns:
            data[col] = np.nan
            if col in ("评论", "视频标题"):
                data[col] = ""
    # 旧文件没有视频id列：从文件名 抖音评论_{id}.xlsx 里反推
    need_id = data["视频id"].isna()
    if need_id.any():
        data.loc[need_id, "视频id"] = data.loc[need_id, "来源文件"].str.extract(r"(\d{15,25})")[0]
    data["视频id"] = data["视频id"].astype(str).str.replace(r"\.0$", "", regex=True)
    data["视频标题"] = data["视频标题"].fillna("").astype(str)

    data["评论"] = data["评论"].astype(str)
    data["类型"] = data["类型"].astype(str).str.strip()
    data["ip属地"] = data["ip属地"].fillna("未知").astype(str).str.strip().replace("", "未知")
    # 时间、点赞：老文件缺列也能跑
    data["评论时间"] = pd.to_datetime(data["评论时间"], errors="coerce")
    data["点赞数"] = pd.to_numeric(data["点赞数"], errors="coerce").fillna(0).astype(int)
    data = data[data["评论"].str.strip() != ""]
    return data.reset_index(drop=True)


def tokenize(df, use_weight=True):
    """分词。use_weight=True 时按 1+log1p(点赞数) 加权，让高赞评论的词更突出。"""
    counter = Counter()
    for text, likes in zip(df["评论"], df["点赞数"]):
        w_boost = 1.0 + math.log1p(max(0, likes)) if use_weight else 1.0
        for w in jieba.cut(clean_text(text)):
            w = w.strip()
            if len(w) < 2 or w.lower() in NOISE_WORDS or w in STOPWORDS or NOISE_RE.fullmatch(w):
                continue
            counter[w] += w_boost
    return counter


def make_mask(shape, width=1600, height=1000):
    """用 numpy 生成词云蒙版，不依赖外部图片"""
    if shape == "rect":
        return None
    yy, xx = np.mgrid[0:height, 0:width]
    cx, cy = width / 2, height / 2
    if shape == "circle":
        r = min(width, height) / 2 * 0.92
        inside = (xx - cx) ** 2 + (yy - cy) ** 2 <= r ** 2
    else:  # heart
        x = (xx - cx) / (width * 0.46)
        y = (cy - yy) / (height * 0.46)
        inside = (x ** 2 + y ** 2 - 1) ** 3 - x ** 2 * y ** 3 <= 0
    mask = np.full((height, width), 255, dtype=np.uint8)
    mask[inside] = 0
    return mask


def draw_wordcloud(counter, topn, out_png, shape="rect", colormap="viridis", title=None):
    if not counter:
        print("没有可用词汇，跳过词云")
        return
    freq = {k: v for k, v in counter.most_common(topn)}
    wc = WordCloud(
        font_path=FONT_PATH,
        width=1600,
        height=1000,
        background_color="white",
        max_words=topn,
        colormap=colormap,
        prefer_horizontal=0.95,
        collocations=False,
        mask=make_mask(shape),
        contour_width=2 if shape != "rect" else 0,
        contour_color="#4C72B0",
        random_state=42,
    ).generate_from_frequencies(freq)
    wc.to_file(out_png)
    print(f"词云{('（' + title + '）') if title else ''} -> {out_png}")


def draw_ip_chart(data, out_png, top=15):
    counts = data["ip属地"].value_counts().head(top)
    fig, ax = plt.subplots(figsize=(10, 6))
    ax.barh(counts.index[::-1], counts.values[::-1], color="#4C72B0")
    ax.set_xlabel("评论数")
    ax.set_title(f"IP 属地分布 Top{len(counts)}")
    for i, v in enumerate(counts.values[::-1]):
        ax.text(v, i, f" {v}", va="center", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)
    print(f"属地分布 -> {out_png}")


def draw_length_chart(data, out_png):
    lens = data["评论"].str.len()
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.hist(lens.clip(upper=200), bins=40, color="#DD8452", edgecolor="white")
    ax.set_xlabel("评论字数")
    ax.set_ylabel("条数")
    ax.set_title("评论长度分布")
    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)
    print(f"长度分布 -> {out_png}")


def draw_time_charts(data, out_dir, stamp):
    """按天趋势 + 一天内小时分布，无有效时间则跳过"""
    t = data.dropna(subset=["评论时间"])
    if t.empty:
        print("评论时间和点赞数：本次数据无有效时间，跳过时间分析（重新爬取后会生成）")
        return None
    # 按天
    daily = t.groupby(t["评论时间"].dt.date).size()
    if len(daily) > 1:
        fig, ax = plt.subplots(figsize=(11, 5))
        ax.plot(pd.to_datetime(daily.index), daily.values, marker="o", color="#55A868")
        ax.set_xlabel("日期")
        ax.set_ylabel("评论数")
        ax.set_title("每日评论量趋势")
        fig.autofmt_xdate()
        fig.tight_layout()
        p1 = os.path.join(out_dir, f"时间趋势_{stamp}.png")
        fig.savefig(p1, dpi=150)
        plt.close(fig)
        print(f"时间趋势 -> {p1}")

    # 一天内小时分布
    hourly = t["评论时间"].dt.hour.value_counts().reindex(range(24), fill_value=0)
    fig, ax = plt.subplots(figsize=(10, 5))
    ax.bar(hourly.index, hourly.values, color="#8172B2")
    ax.set_xticks(range(24))
    ax.set_xlabel("小时")
    ax.set_ylabel("评论数")
    ax.set_title("一天内评论时段分布")
    fig.tight_layout()
    p2 = os.path.join(out_dir, f"时段分布_{stamp}.png")
    fig.savefig(p2, dpi=150)
    plt.close(fig)
    print(f"时段分布 -> {p2}")
    return daily


def draw_like_chart(data, out_png, top=20):
    """点赞最多的评论 Top N（横向条形，配文截断）"""
    d = data.nlargest(top, "点赞数")
    if d.empty or d["点赞数"].max() <= 0:
        print("点赞数全为 0，跳过高赞评论图")
        return
    labels = [
        (s[:16] + "…") if len(s) > 16 else s
        for s in d["评论"].astype(str).tolist()
    ][::-1]
    fig, ax = plt.subplots(figsize=(10, max(5, 0.42 * len(d))))
    ax.barh(labels, d["点赞数"].values[::-1], color="#C44E52")
    ax.set_xlabel("点赞数")
    ax.set_title(f"高赞评论 Top{len(d)}")
    for i, v in enumerate(d["点赞数"].values[::-1]):
        ax.text(v, i, f" {v}", va="center", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_png, dpi=150)
    plt.close(fig)
    print(f"高赞评论 -> {out_png}")


def analyze(data, out_dir, stamp, args):
    """对一份已加载的数据做完整分析，结果输出到 out_dir"""
    args = argparse.Namespace(**vars(args))
    args.out = out_dir
    os.makedirs(out_dir, exist_ok=True)
    print(f"共 {len(data)} 条记录")
    print(data["类型"].value_counts().to_string())
    if data["点赞数"].sum() > 0:
        print(f"点赞数：总计 {data['点赞数'].sum()}，最高 {data['点赞数'].max()}")
    if data["评论时间"].notna().any():
        print(f"时间范围：{data['评论时间'].min()} ~ {data['评论时间'].max()}")

    use_weight = not args.no_weight

    counter = tokenize(data, use_weight)
    print(f"有效词汇 {len(counter)} 个，Top20: {[(k, round(v, 1)) for k, v in counter.most_common(20)]}")

    draw_wordcloud(counter, args.topn,
                   os.path.join(args.out, f"词云_{stamp}.png"),
                   shape=args.shape, title="点赞加权" if use_weight else "纯词频")
    # 纯词频对照版（weighted 时才额外产出）
    if use_weight:
        raw_counter = tokenize(data, use_weight=False)
        draw_wordcloud(raw_counter, args.topn,
                       os.path.join(args.out, f"词云_词频版_{stamp}.png"),
                       shape=args.shape, colormap="plasma", title="纯词频")
    else:
        raw_counter = counter

    draw_ip_chart(data, os.path.join(args.out, f"属地分布_{stamp}.png"))
    draw_length_chart(data, os.path.join(args.out, f"长度分布_{stamp}.png"))
    daily = draw_time_charts(data, args.out, stamp)
    draw_like_chart(data, os.path.join(args.out, f"高赞评论_{stamp}.png"))

    top_words = pd.DataFrame(raw_counter.most_common(500), columns=["词", "频次"])
    top_words["频次"] = top_words["频次"].round(1)
    top_words["占比%"] = (top_words["频次"] / max(1, top_words["频次"].sum()) * 100).round(2)

    hot_words = pd.DataFrame(counter.most_common(500), columns=["词", "加权热度"])
    hot_words["加权热度"] = hot_words["加权热度"].round(2)

    ip_stats = (
        data.groupby("ip属地")
        .agg(评论数=("评论", "size"), 独立用户=("昵称", "nunique"), 总点赞=("点赞数", "sum"))
        .sort_values("评论数", ascending=False)
        .reset_index()
    )
    hot = data.assign(字数=data["评论"].str.len()).nlargest(50, "字数")[
        ["类型", "昵称", "ip属地", "评论", "字数", "点赞数", "评论时间", "来源文件"]
    ]
    like_top = data.nlargest(50, "点赞数")[
        ["类型", "昵称", "ip属地", "评论", "点赞数", "评论时间", "来源文件"]
    ]

    report = os.path.join(args.out, f"分析报告_{stamp}.xlsx")
    with pd.ExcelWriter(report, engine="openpyxl") as writer:
        top_words.to_excel(writer, sheet_name="词频Top500", index=False)
        hot_words.to_excel(writer, sheet_name="热度Top500", index=False)
        ip_stats.to_excel(writer, sheet_name="属地统计", index=False)
        hot.to_excel(writer, sheet_name="长评Top50", index=False)
        like_top.to_excel(writer, sheet_name="高赞Top50", index=False)
        if daily is not None:
            daily_df = daily.rename("评论数").reset_index()
            daily_df.columns = ["日期", "评论数"]
            daily_df.to_excel(writer, sheet_name="每日评论量", index=False)
        data.to_excel(writer, sheet_name="原始数据", index=False)
    print(f"报告 -> {report}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file", nargs="?", help="指定 xlsx，默认分析全部视频")
    parser.add_argument("--topn", type=int, default=200, help="词云词数")
    parser.add_argument("--shape", default="rect", choices=["rect", "circle", "heart"], help="词云形状")
    parser.add_argument("--no-weight", action="store_true", help="词云不按点赞加权")
    parser.add_argument("--merge", action="store_true", help="所有视频合并成一份分析")
    parser.add_argument("--out", default=None, help="自定义输出目录（默认放在对应视频目录下）")
    args = parser.parse_args()

    if args.file:
        files = [args.file]
    else:
        files = sorted(glob.glob(os.path.join(DATA_DIR, "*", "抖音评论_*.xlsx")))
        files += sorted(glob.glob(os.path.join(BASE_DIR, "抖音评论_*.xlsx")))
    if not files:
        print("未找到 Excel 文件")
        return

    if args.merge:
        data = load(files)
        print(f"合并分析：读取 {len(files)} 个文件")
        analyze(data, args.out or MERGE_DIR, "汇总", args)
        return

    for f in files:
        data = load([f])
        if data.empty:
            print(f"跳过空文件：{f}")
            continue
        vid = data["视频id"].iloc[0]
        title = data["视频标题"].iloc[0]
        if args.out:
            out_dir = args.out
        elif os.path.dirname(os.path.dirname(os.path.abspath(f))) == DATA_DIR:
            out_dir = os.path.join(os.path.dirname(os.path.abspath(f)), "分析结果")
        else:
            out_dir = os.path.join(DATA_DIR, vid, "分析结果")
        print(f"\n===== {vid} {title} =====")
        analyze(data, out_dir, vid, args)


if __name__ == "__main__":
    main()
