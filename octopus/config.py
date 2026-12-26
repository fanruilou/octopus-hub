"""读取 config.json。所有路径都相对于项目根目录。"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _strip_comments(obj):
    """去掉以下划线开头的说明字段，程序里不用它们。"""
    if isinstance(obj, dict):
        return {k: _strip_comments(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_comments(x) for x in obj]
    return obj


def _guard_data(d: Path):
    """数据目录绝不能进仓库：在里面放一个"全部忽略"的 .gitignore，外面那份被删了、改坏了也挡得住。"""
    d.mkdir(parents=True, exist_ok=True)
    if d == ROOT or ROOT not in d.parents:
        return                                    # 放在项目外面的目录不去动它
    for name, text in (
        (".gitignore", "# 这里是真实数据，任何文件都不进仓库\n*\n"),
        ("不要上传这个文件夹.txt", "这里是真实的巡查内容、人名和经验卡片，不要传到 GitHub。\n"
                              "用 Git 或 GitHub Desktop 上传时会自动跳过；在网页上拖文件时不会跳过，请不要把这个文件夹拖进去。\n"),
    ):
        if not (d / name).exists():
            (d / name).write_text(text, encoding="utf-8")


def load_config(path=None):
    path = Path(path) if path else ROOT / "config.json"
    with open(path, encoding="utf-8") as f:
        cfg = _strip_comments(json.load(f))
    _guard_data((ROOT / cfg["数据目录"]).resolve())
    return cfg


def resolve(rel):
    """把配置里的相对路径变成绝对路径。"""
    p = Path(rel)
    return p if p.is_absolute() else ROOT / p
