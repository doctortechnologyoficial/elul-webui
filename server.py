#!/usr/bin/env python3
"""Porteiro do Elul: serve a WebUI e recebe o input do cliente.

Rotas:
  GET  /            -> WebUI
  GET  /health      -> {"ok": true, "service": "elul-gateway", "version": "2026-12-18-raw4", "cortex": bool}
  POST /api/chat    -> {"message": "...", "attachment": {...}?}
                       attachment: {name, mimetype, size, base64, message_type}
                       responde {route, paragraphs, media?}

Se CORTEX_WEBHOOK_URL estiver definida, a rota "cortex" (texto ou mídia)
é encaminhada de verdade ao webhook do Córtex Mestre (n8n), com o payload
no formato do receptor omnicanal (RAG Argon): message, caption, mimetype,
message_type e base64. Se o webhook responder JSON com "reply" (texto) ou
"paragraphs" (lista), essa é a resposta mostrada ao cliente. Sem webhook,
o porteiro responde com o encaminhamento simulado, dito com honestidade.

CORTEX_WEBHOOK_TOKEN (opcional) vai como Authorization: Bearer.
"""
import base64
import json
import os
import unicodedata
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).parent
PORT = int(os.environ.get("ELUL_PORT", "8787"))
WEBHOOK_URL = os.environ.get("CORTEX_WEBHOOK_URL", "").strip()
WEBHOOK_TOKEN = os.environ.get("CORTEX_WEBHOOK_TOKEN", "").strip()
WEBHOOK_TIMEOUT = float(os.environ.get("CORTEX_WEBHOOK_TIMEOUT", "90"))

MAX_MEDIA_BYTES = 4 * 1024 * 1024
# 4 MB de mídia em base64 viram ~5,4 MB; teto do corpo com folga para a legenda.
MAX_BODY_BYTES = 6 * 1024 * 1024 + 64 * 1024

MEDIA_PREFIXES = ("image/", "audio/", "video/")
MEDIA_DOCS = (
    "application/pdf",
    "application/msword",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.ms-powerpoint",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/rtf",
    "text/plain",
    "text/csv",
    "application/json",
    "application/xml",
    "text/xml",
)
DOC_EXTS = ("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
            "csv", "txt", "json", "xml", "odt", "ods", "rtf")


def normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text.lower())
    return "".join(c for c in decomposed if unicodedata.category(c) != "Mn")


def has(text: str, words) -> bool:
    return any(word in text for word in words)


def media_kind(mimetype: str) -> str:
    if mimetype.startswith("image/"):
        return "imagem"
    if mimetype.startswith("audio/"):
        return "audio"
    if mimetype.startswith("video/"):
        return "video"
    return "documento"


def supported_media(mimetype: str, name: str) -> bool:
    base = mimetype.split(";")[0].strip().lower()
    if base.startswith(MEDIA_PREFIXES) or base in MEDIA_DOCS or base.startswith("text/"):
        return True
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext in DOC_EXTS


def call_cortex(payload: dict):
    """Encaminha ao webhook do córtex. Devolve paragraphs ou None."""
    if not WEBHOOK_URL or print("cortex call", bool(WEBHOOK_URL), flush=True, file=__import__("sys").stderr):
        return None
    data = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        WEBHOOK_URL, data=data, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "DoctorTechnology-ElulGateway/1.0"},
    )
    if WEBHOOK_TOKEN:
        req.add_header("Authorization", f"Bearer {WEBHOOK_TOKEN}")
        req.add_header("X-Elul-Webhook-Key", WEBHOOK_TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=WEBHOOK_TIMEOUT) as resp:
            body = resp.read(1024 * 1024); print("cortex body", resp.status, len(body), resp.headers.get_content_type(), resp.headers.get("Content-Encoding"), body[:40], flush=True, file=__import__("sys").stderr)
    except Exception as e:
        print(f"cortex webhook falhou: {e}", flush=True, file=__import__("sys").stderr)
        return None
    try:
        parsed, _ = json.JSONDecoder().raw_decode((body or b"{}").decode("utf-8", "replace"))
        if  isinstance(parsed, list): parsed = parsed[0] if parsed else {}
    except json.JSONDecodeError as e:
        print("cortex decode erro", e.msg, e.pos, flush=True, file=__import__("sys").stderr); text = body.decode("utf-8", "replace").strip()
        return [text] if text else None
    print("cortex parsed", type(parsed), list(parsed.keys()) if isinstance(parsed, dict) else type(parsed), flush=True, file=__import__("sys").stderr)
    paragraphs = parsed.get("paragraphs")
    if isinstance(paragraphs, list) and paragraphs:
        return [str(p) for p in paragraphs]
    reply = parsed.get("reply") or parsed.get("output") or parsed.get("text") or parsed.get("response")
    if reply:
        return [str(reply)]
    return None


HUMAN_WORDS = ("urgente", "emergencia", "reclamacao", "irritado", "irritada",
               "absurdo", "falar com uma pessoa", "falar com alguem",
               "atendente humano", "humano", "pessoa de verdade", "gerente", "dono")
CORTEX_WORDS = ("orcamento", "quanto custa", "preco", "valor", "diagnostico",
                "consertar", "conserto", "reparo", "agendar", "agendamento",
                "comprar", "notebook", "computador", "celular", "quebrou",
                "nao liga", "tela", "formatar", "upgrade", "montar")
SIMPLE_WORDS = ("horario", "funcionamento", "abre", "fecha", "endereco",
                "onde fica", "localizacao")
GREET_WORDS = ("oi", "ola", "bom dia", "boa tarde", "boa noite", "e ai", "opa")
THANKS_WORDS = ("obrigado", "obrigada", "valeu", "brigado")
WHO_WORDS = ("quem e voce", "seu nome", "o que voce faz", "o que voces fazem", "servicos")


def route(message: str, attachment: dict | None) -> dict:
    if attachment:
        kind = media_kind(str(attachment.get("mimetype", "")).lower())
        by_kind = {
            "imagem": "Recebi sua imagem. Mídia pede olho, então encaminhei ao córtex, que aciona o especialista de visão para olhar com calma e responder por aqui.",
            "audio": "Recebi seu áudio. Encaminhei ao córtex, que transcreve sua voz e aciona o especialista certo a partir do que você falou.",
            "video": "Recebi seu vídeo. Encaminhei ao córtex, que analisa as imagens e o som e devolve a resposta por aqui mesmo.",
            "documento": "Recebi seu documento. Encaminhei ao córtex, que lê o conteúdo e aciona o especialista certo para te responder.",
        }
        paragraphs = [by_kind[kind]]
        if message:
            paragraphs.append(f"Sua legenda foi junto: “{message}”")
        return {"route": "cortex", "media": kind, "paragraphs": paragraphs}

    text = normalize(message)
    if has(text, HUMAN_WORDS):
        return {"route": "humano", "paragraphs": [
            "Entendi, e sinto muito pelo transtorno. Isso é caso de gente, não de robô: eu já separo o resumo da nossa conversa e passo o bastão para a equipe da Doctor Technology cuidar de você pessoalmente.",
        ], "action": {
            "label": "Solicitar bastão humano",
            "doneLabel": "Bastão solicitado ✓",
            "route": "humano",
            "paragraphs": ["Pronto: pedido de bastão humano registrado. A equipe entra nesta mesma conversa com tudo que você já me contou."],
        }}
    if has(text, CORTEX_WORDS):
        if has(text, ("status", "como esta", "pronto", "ficou pronto")):
            return {"route": "cortex", "paragraphs": [
                "Boa pergunta — status de conserto eu consulto lá dentro, no sistema da casa. Encaminhei sua mensagem ao córtex, que aciona o especialista certo e devolve a resposta por aqui mesmo.",
            ]}
        return {"route": "cortex", "paragraphs": [
            "Isso pede cérebro, não só porteiro — e é exatamente para isso que eu existo. Encaminhei seu pedido ao córtex da Doctor Technology, que chama o especialista certo para avaliar e montar a resposta.",
            "Me conta um pouco mais enquanto isso: qual é o aparelho e o que aconteceu com ele? Quanto mais detalhe, mais certeiro o retorno.",
        ]}
    if has(text, SIMPLE_WORDS):
        return {"route": "imediato", "paragraphs": [
            "Essa eu respondo na porta mesmo, sem acordar o córtex inteiro.",
            "Só um cuidado: os horários e o endereço oficiais ainda não foram ligados a esta tela, então não vou inventar número para você. Assim que a base real entrar, essa resposta vem instantânea e exata.",
        ]}
    if has(text, GREET_WORDS):
        return {"route": "imediato", "paragraphs": [
            "Oi! Que bom te ver por aqui. Eu sou o Elul, o porteiro inteligente da Doctor Technology.",
            "Posso responder o simples na hora, levar um orçamento ou diagnóstico para o córtex, ou chamar uma pessoa da equipe se o caso pedir. Por onde começamos?",
        ]}
    if has(text, THANKS_WORDS):
        return {"route": "imediato", "paragraphs": [
            "Por nada! Luz para propagar, não para apagar. Se precisar de mais alguma coisa, é só dar um oi.",
        ]}
    if has(text, WHO_WORDS):
        return {"route": "imediato", "paragraphs": [
            "Eu sou o Elul de Andrade Claudino, o Irmão de Aço — a porta de conversa da Doctor Technology.",
            "Meu trabalho é receber você, responder o simples de imediato, encaminhar o complexo para o córtex de especialistas e passar o bastão para um humano quando o caso é delicado. Cada mensagem na camada certa.",
        ]}
    return {"route": "cortex", "paragraphs": [
        "Recebi! Essa eu prefiro não responder no chute: encaminhei para o córtex avaliar com calma e te devolver a resposta certa por aqui.",
        "Se quiser, me dá mais um detalhe do que você precisa — ajuda o especialista a acertar de primeira.",
    ]}


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (ROOT / "index.html").read_bytes().replace(b"https://n8n.doctortechnology.com.br/webhook/receptor-omnicanal",b"/api/chat"), "text/html; charset=utf-8")
        elif self.path == "/health":
            self._send(200, json.dumps(
                {"ok": True, "service": "elul-gateway", "version": "2026-12-18-raw4", "cortex": bool(WEBHOOK_URL)}))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        if self.path != "/api/chat":
            self._send(404, json.dumps({"error": "not found"}))
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length > MAX_BODY_BYTES:
            self._send(413, json.dumps(
                {"error": "arquivo acima do limite de 4 MB"}, ensure_ascii=False))
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError as e:
            payload = {}
        message = str(payload.get("message", "")).strip()
        attachment = payload.get("attachment") or None
        if attachment:
            mimetype = str(attachment.get("mimetype", "")).lower()
            name = str(attachment.get("name", ""))
            if not supported_media(mimetype, name):
                self._send(415, json.dumps(
                    {"error": "tipo de arquivo não suportado"}, ensure_ascii=False))
                return
            encoded = str(attachment.get("base64", ""))
            if encoded:
                try:
                    decoded_size = len(base64.b64decode(encoded, validate=False))
                except (ValueError, TypeError):
                    self._send(400, json.dumps(
                        {"error": "arquivo inválido"}, ensure_ascii=False))
                    return
                if decoded_size > MAX_MEDIA_BYTES:
                    self._send(413, json.dumps(
                        {"error": "arquivo acima do limite de 4 MB"}, ensure_ascii=False))
                    return
                attachment = {**attachment, "size": decoded_size}
            elif int(attachment.get("size", 0) or 0) > MAX_MEDIA_BYTES:
                self._send(413, json.dumps(
                    {"error": "arquivo acima do limite de 4 MB"}, ensure_ascii=False))
                return
        if not message and not attachment:
            self._send(400, json.dumps({"error": "message vazia"}))
            return

        result = route(message, attachment); print("chat route", result.get("route"), bool(WEBHOOK_URL), flush=True, file=__import__("sys").stderr)
        if result["route"] == "cortex" and WEBHOOK_URL:
            cortex_payload = {
                "source": "webui-elul",
                "canal_origem": "site",
                "tenant_id": "doctor_tech",
                "chatInput": message,
                "sessionId": str(payload.get("session_id") or "site-anonimo"),
                "message": message,
                "caption": message,
                "message_type": (attachment or {}).get("message_type", "text"),
                "mimetype": (attachment or {}).get("mimetype", ""),
                "file_name": (attachment or {}).get("name", ""),
                "base64": (attachment or {}).get("base64", ""),
            }
            paragraphs = call_cortex(cortex_payload); print("cortex paragraphs", type(paragraphs).__name__, len(paragraphs) if paragraphs else 0, [len(str(p)) for p in paragraphs] if paragraphs else [], flush=True, file=__import__("sys").stderr)
            if paragraphs:
                joined = chr(10).join(paragraphs); result = {**result, "paragraphs": paragraphs, "output": joined, "text": joined, "reply": joined, "response": joined, "cortex": True}
        self._send(200, json.dumps(result, ensure_ascii=False))

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True, file=__import__("sys").stderr)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
