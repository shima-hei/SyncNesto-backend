"""REST APIの版付きURLと既存URLに共通のパス判定。"""

API_V1_PREFIX = "/v1"


def unversioned_api_path(path: str) -> str:
    """認証やキャッシュの判定に使う、版を含まない業務APIパスを返す。"""
    if path.startswith(f"{API_V1_PREFIX}/"):
        return path.removeprefix(API_V1_PREFIX)
    return path
