"""扩展自行提供页面资源，本体只询问已安装扩展的资源目录。"""

from pathlib import Path


def get_assets() -> Path:
    return Path(__file__).resolve().parent / "assets"
