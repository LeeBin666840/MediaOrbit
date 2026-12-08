"""Business region priority, transcribed from the user's reference screenshot.

Priority is display/selection order, not X trend rank or upstream support.
Actual WOEIDs and availability always come from X's location response.
"""
PRIORITY_REGIONS = (
    ("IN", "印度"),
    ("ES", "西班牙"),
    ("IT", "意大利"),
    ("TH", "泰国"),
    ("ID", "印度尼西亚"),
    ("MX", "墨西哥"),
    ("BR", "巴西"),
    ("VN", "越南"),
    ("AU", "澳大利亚"),
    ("FR", "法国"),
    ("JP", "日本"),
    ("PL", "波兰"),
    ("MY", "马来西亚"),
    ("TR", "土耳其"),
    ("GB", "英国"),
    ("TW", "中国台湾"),
    ("SG", "新加坡"),
    ("AE", "阿拉伯联合酋长国"),
    ("CO", "哥伦比亚"),
    ("EG", "埃及"),
)
# Configured business targets, NOT a guarantee that X supplies every country.
SUPPORTED_REGIONS = [code for code, _ in PRIORITY_REGIONS]


def region_priority(code):
    return next((index for index, (key, _) in enumerate(PRIORITY_REGIONS, 1) if key == code), None)


def region_options(available):
    actual = {item["code"]: item for item in available}
    options = []
    for priority, (code, display_name) in enumerate(PRIORITY_REGIONS, 1):
        match = actual.get(code)
        options.append({"code": code, "name": match["name"] if match else display_name,
                        "display_name": display_name, "priority": priority,
                        "woeid": match["woeid"] if match else None, "supported": bool(match),
                        "label": f"{code} {display_name} · 优先级 #{priority}",
                        "unavailable_reason": "" if match else "X 当前地区接口未提供该地区榜单"})
    for item in available:
        if item["code"] in SUPPORTED_REGIONS: continue
        options.append({**item, "display_name": item["name"], "priority": None,
                        "supported": True, "unavailable_reason": ""})
    return options
