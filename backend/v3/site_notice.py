"""Aviso temporário do site (manutenção agendada).

O aviso expira sozinho em um horário absoluto (UTC). Não depende de redeploy nem
do horário em que o processo subiu: no Render o serviço reinicia (deploy, troca
de variável, hibernação) e um prazo "início + 2 h" recomeçaria a contar.

Variáveis de ambiente (opcionais, alteráveis no painel do Render):
- SIDERAL_NOTICE_UNTIL: fim do aviso em ISO-8601 (ex.: 2026-12-05T19:00:00Z).
- SIDERAL_NOTICE_ENABLED: "0" desliga o aviso imediatamente.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

NOTICE_ID = "manutencao-3.1.53"
CURRENT_VERSION = "3.1.23 Patch Nowcasting"
NEXT_VERSION = "3.1.53"
MESSAGE = (
    "Atualização agendada nesta semana para melhorias no backend e na velocidade do site. "
    f"Versão atual: {CURRENT_VERSION}. Próxima: {NEXT_VERSION}. Agradecemos a compreensão."
)
# Padrão: 2 h a partir da publicação desta alteração. Ajuste por SIDERAL_NOTICE_UNTIL.
DEFAULT_UNTIL = "2026-12-05T19:00:00Z"


def _parse_until(raw: str) -> datetime:
    value = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def expires_at() -> datetime:
    raw = os.environ.get("SIDERAL_NOTICE_UNTIL", "").strip()
    if raw:
        try:
            return _parse_until(raw)
        except ValueError:
            pass
    return _parse_until(DEFAULT_UNTIL)


def snapshot(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    until = expires_at()
    enabled = os.environ.get("SIDERAL_NOTICE_ENABLED", "1").strip() != "0"
    active = enabled and now < until
    payload: dict[str, Any] = {"active": active}
    if active:
        payload.update({
            "id": NOTICE_ID,
            "message": MESSAGE,
            "currentVersion": CURRENT_VERSION,
            "nextVersion": NEXT_VERSION,
            "expiresAt": until.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
    return payload


_SCRIPT = r"""(function(){
var n=__NOTICE__;
if(!n||!n.active||Date.now()>=Date.parse(n.expiresAt))return;
var key="sideral-notice-dismissed:"+n.id;
try{if(localStorage.getItem(key))return;}catch(e){}
function show(){
if(document.getElementById("sideral-site-notice"))return;
var box=document.createElement("div");
box.id="sideral-site-notice";
box.setAttribute("role","status");
box.style.cssText="position:fixed;left:12px;bottom:12px;z-index:2147483000;max-width:min(420px,calc(100vw - 24px));"+
"box-sizing:border-box;padding:10px 36px 10px 14px;border-radius:8px;background:rgba(17,24,39,.94);color:#f9fafb;"+
"font:13px/1.45 system-ui,-apple-system,'Segoe UI',Roboto,sans-serif;box-shadow:0 4px 16px rgba(0,0,0,.3);border-left:4px solid #f59e0b;";
var text=document.createElement("div");
text.textContent=n.message;
var close=document.createElement("button");
close.type="button";
close.setAttribute("aria-label","Fechar aviso");
close.textContent="×";
close.style.cssText="position:absolute;top:4px;right:6px;border:0;background:none;color:#d1d5db;font-size:20px;line-height:1;cursor:pointer;padding:2px 6px;";
close.onclick=function(){box.remove();try{localStorage.setItem(key,"1");}catch(e){}};
box.appendChild(text);box.appendChild(close);
document.body.appendChild(box);
setTimeout(function(){box.remove();},Math.max(0,Date.parse(n.expiresAt)-Date.now()));
}
if(document.body)show();else document.addEventListener("DOMContentLoaded",show);
})();
"""


def script(now: datetime | None = None) -> bytes:
    data = snapshot(now)
    if not data["active"]:
        return b"/* Sideral: nenhum aviso ativo. */\n"
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return _SCRIPT.replace("__NOTICE__", payload).encode("utf-8")
