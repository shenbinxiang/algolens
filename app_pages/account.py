"""账号设置页：只显示脱敏状态，敏感表单由 ASGI 路由处理。"""

import streamlit as st

from algolens.credential_service import CredentialServiceError
from ui_common import (
    get_credential_service,
    get_current_user,
    render_actionable_error,
)

st.subheader("账号设置")
current_user = get_current_user()
if current_user is None:
    render_actionable_error(
        "当前是单用户模式，没有应用内账号。",
        next_step="通过多用户 ASGI 入口启动后再访问此页面。",
        title="账号功能未启用",
    )
    st.stop()

st.write(f"当前账号：**{current_user.username}**")
try:
    status = get_credential_service().get_status(current_user.user_id)
except CredentialServiceError as exc:
    render_actionable_error(
        str(exc),
        next_step="联系管理员检查服务器主密钥配置。",
        title="凭据状态读取失败",
    )
    st.stop()

with st.container(border=True):
    st.markdown("**API 凭据状态**")
    if status is None:
        st.warning("当前未配置用户 API 凭据。")
    else:
        st.write(
            f"Codeforces：已配置（Key 尾号 {status.cf_key_suffix or '未知'}）"
        )
        st.write(
            "DeepSeek：已配置"
            if status.deepseek_configured
            else "DeepSeek：未配置"
        )
        st.caption(
            f"密钥版本 {status.key_version}；"
            f"最近更新 {status.updated_at:%Y-%m-%d %H:%M UTC}"
        )

st.link_button(
    "管理凭据或退出登录",
    "/auth/account",
    icon=":material/security:",
)
st.caption("完整 Secret 不会显示在 Streamlit 页面或浏览器数据载荷中。")
