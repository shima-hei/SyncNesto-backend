"""LIKE検索のリテラル変換。"""


def escape_like(q: str) -> str:
    """検索語のバックスラッシュとワイルドカードをエスケープする。"""
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
