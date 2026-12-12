"""身份 / 权限 / 数据范围：S2-IAM 与 S6-SOPR-006 的接口桩。

生产对接点（README 同步写明）：
- 网关（S2-IAM 的 API Gateway 插件）校验 JWT 后向下游注入下列请求头；
  本服务 *不* 自己解析令牌，只信网关注入的结果 —— 私有化部署里这是常见且更安全的做法；
- `S6-SOPR-006` 的权限模型：权限点形如 `sop_review:export`，按角色授予；
- 数据范围：`X-Site-Scope` 给出可见会所 ID（逗号分隔），为空表示不限（总部角色）。

替换成真实实现时，只需把 :func:`get_current_user` 换成调用 S2-IAM 的 `/introspect`
或读取网关头，其它代码不动。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import Header, Request

from app.errors import PermissionDenied

EXPORT_PERMISSION = "sop_review:export"

#: S6-SOPR-006 里允许导出的角色（与权限点二选一，任一满足即可）
EXPORT_ROLES: tuple[str, ...] = ("sop_admin", "sop_reviewer", "site_manager", "org_admin")


@dataclass(frozen=True)
class CurrentUser:
    user_id: str
    org_id: str
    roles: tuple[str, ...] = ()
    permissions: tuple[str, ...] = ()
    site_scope: tuple[str, ...] | None = None
    display_name: str = ""

    @property
    def is_admin(self) -> bool:
        return "org_admin" in self.roles

    def can_export(self) -> bool:
        if EXPORT_PERMISSION in self.permissions:
            return True
        return any(role in EXPORT_ROLES for role in self.roles)

    @property
    def scoped_site_ids(self) -> tuple[str, ...] | None:
        if self.site_scope:
            return self.site_scope
        return None


def _split(raw: str | None) -> tuple[str, ...]:
    if not raw:
        return ()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def parse_user(headers: dict[str, str]) -> CurrentUser:
    """从（网关注入的）请求头解析当前用户。缺失则 401。"""

    from fastapi import HTTPException

    user_id = (headers.get("x-user-id") or "").strip()
    org_id = (headers.get("x-org-id") or "").strip()
    if not user_id or not org_id:
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHENTICATED", "message": "缺少 X-User-Id / X-Org-Id（网关未注入身份）"},
        )
    scope = _split(headers.get("x-site-scope"))
    return CurrentUser(
        user_id=user_id,
        org_id=org_id,
        roles=_split(headers.get("x-roles")),
        permissions=_split(headers.get("x-permissions")),
        site_scope=scope or None,
        display_name=(headers.get("x-user-name") or "").strip(),
    )


async def get_current_user(
    request: Request,
    x_user_id: str | None = Header(default=None),
    x_org_id: str | None = Header(default=None),
    x_roles: str | None = Header(default=None),
    x_permissions: str | None = Header(default=None),
    x_site_scope: str | None = Header(default=None),
    x_user_name: str | None = Header(default=None),
) -> CurrentUser:
    headers = {
        "x-user-id": x_user_id or "",
        "x-org-id": x_org_id or "",
        "x-roles": x_roles or "",
        "x-permissions": x_permissions or "",
        "x-site-scope": x_site_scope or "",
        "x-user-name": x_user_name or "",
    }
    user = parse_user(headers)
    request.state.user = user
    return user


def require_export_permission(user: CurrentUser) -> None:
    if not user.can_export():
        raise PermissionDenied(f"当前用户缺少「{EXPORT_PERMISSION}」权限，无法导出复盘数据包。")
