"""
用户认证模块
优化：PBKDF2-HMAC-SHA256 替代单次 SHA256，100,000 次迭代
"""
import hashlib
import json
import logging
import re
import secrets
from datetime import datetime
from typing import Dict, Optional, Tuple

from travel_assistant.config import USERS_FILE

logger = logging.getLogger(__name__)

# ====================== 密码工具 ======================
PBKDF2_ITERATIONS = 100_000
# 密码哈希版本：1 = 旧版单次 SHA256；2 = PBKDF2-HMAC-SHA256。
# 仅 version<2 的记录才允许回退到 SHA256 验证，防止降级攻击。
PASSWORD_VERSION_PBKDF2 = 2


def _load_users_db() -> Dict:
    if USERS_FILE.exists():
        try:
            return json.loads(USERS_FILE.read_text(encoding="utf-8"))
        except Exception:
            logger.warning("加载 users.json 失败，将使用空用户库", exc_info=True)
            return {}
    return {}


def _save_users_db(data: Dict):
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    USERS_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _hash_password(password: str, salt: Optional[str] = None) -> Tuple[str, str]:
    """PBKDF2-HMAC-SHA256，100,000 次迭代，抵抗暴力破解。"""
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt.encode("utf-8"),
        PBKDF2_ITERATIONS,
    )
    return dk.hex(), salt


# ====================== 用户操作 ======================
def register_user(username: str, password: str) -> Tuple[bool, str]:
    username = (username or "").strip()
    if not username or len(username) < 2:
        return False, "❌ 用户名至少需要 2 个字符"
    if not password or len(password) < 4:
        return False, "❌ 密码至少需要 4 个字符"
    if not re.match(r"^[a-zA-Z0-9_\u4e00-\u9fff]+$", username):
        return False, "❌ 用户名只能包含字母、数字、下划线和中文"
    users = _load_users_db()
    if username in users:
        return False, f"❌ 用户名 '{username}' 已被注册"
    pw_hash, salt = _hash_password(password)
    users[username] = {
        "password_hash": pw_hash,
        "salt": salt,
        "password_version": PASSWORD_VERSION_PBKDF2,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "last_login": None,
    }
    _save_users_db(users)
    logger.info("用户注册成功: %s", username)
    return True, f"✅ 注册成功！欢迎 {username}"


def login_user(username: str, password: str) -> Tuple[bool, str]:
    username = (username or "").strip()
    if not username or not password:
        return False, "❌ 请输入用户名和密码"
    users = _load_users_db()
    if username not in users:
        return False, "❌ 用户名不存在"
    user_info = users[username]
    # 缺失 password_version 视为旧版(1)，仅这类记录才允许 SHA256 回退验证
    pw_version = user_info.get("password_version", 1)
    pw_hash, _ = _hash_password(password, user_info["salt"])
    if pw_hash != user_info["password_hash"]:
        if pw_version >= PASSWORD_VERSION_PBKDF2:
            # 已是 PBKDF2 记录：绝不回退到 SHA256，杜绝降级攻击
            return False, "❌ 密码错误"
        # 仅旧版(SHA256)记录尝试回退验证
        old_hash = hashlib.sha256(
            (user_info["salt"] + password).encode("utf-8")
        ).hexdigest()
        if old_hash == user_info["password_hash"]:
            # 旧密码验证通过 → 自动升级为 PBKDF2 并标记版本，后续不再回退
            new_hash, new_salt = _hash_password(password)
            user_info["password_hash"] = new_hash
            user_info["salt"] = new_salt
            user_info["password_version"] = PASSWORD_VERSION_PBKDF2
            _save_users_db(users)
            logger.info("用户 %s 密码已从 SHA256 升级至 PBKDF2", username)
        else:
            return False, "❌ 密码错误"
    elif pw_version < PASSWORD_VERSION_PBKDF2:
        # PBKDF2 验证通过但记录未标记版本（如旧数据），补标记以关闭回退通道
        user_info["password_version"] = PASSWORD_VERSION_PBKDF2
        _save_users_db(users)
    users[username]["last_login"] = datetime.now().isoformat(timespec="seconds")
    _save_users_db(users)
    logger.info("用户登录成功: %s", username)
    return True, f"✅ 登录成功！欢迎回来 {username}"


def change_password(
    username: str, old_password: str, new_password: str
) -> Tuple[bool, str]:
    success, msg = login_user(username, old_password)
    if not success:
        return False, msg.replace("登录", "验证")
    if not new_password or len(new_password) < 4:
        return False, "❌ 新密码至少需要 4 个字符"
    users = _load_users_db()
    pw_hash, salt = _hash_password(new_password)
    users[username]["password_hash"] = pw_hash
    users[username]["salt"] = salt
    users[username]["password_version"] = PASSWORD_VERSION_PBKDF2
    _save_users_db(users)
    logger.info("用户 %s 密码修改成功", username)
    return True, "✅ 密码修改成功！"