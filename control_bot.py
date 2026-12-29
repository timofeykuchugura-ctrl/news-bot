"""Persistent Telegram control process for TIMNEWS.

The scheduled GitHub Actions job remains responsible for automatic news discovery.
This process handles owner commands, submitted stories, and inline review buttons.
"""
import html
import json
import os
import time
import uuid

import requests
import news_bot as core

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]
OWNER_IDS = {
    value.strip()
    for value in os.environ.get("OWNER_IDS", os.environ.get("OWNER_ID", "")).split(",")
    if value.strip()
}
if not OWNER_IDS:
    raise RuntimeError("Set OWNER_IDS to the comma-separated Telegram user IDs.")

API = f"https://api.telegram.org/bot{TOKEN}"
DATA_FILE = os.environ.get("CONTROL_DATA_FILE", "control_data.json")
MENU = {
    "keyboard": [
        [{"text": "➕ Предложить новость"}, {"text": "🗂 Черновики"}],
        [{"text": "⚙️ Настройки"}],
    ],
    "resize_keyboard": True,
}

def load_data():
    try:
        with open(DATA_FILE, encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        data = {}
    data.setdefault("drafts", {})
    data.setdefault("submissions", {})
    data.setdefault("editing", {})
    return data

def save_data(data):
    temporary = DATA_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)
    os.replace(temporary, DATA_FILE)

def api(method, **payload):
    response = requests.post(f"{API}/{method}", json=payload, timeout=40)
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(result.get("description", "Telegram API error"))
    return result.get("result")

def send(chat_id, text, **kwargs):
    return api("sendMessage", chat_id=chat_id, text=text, **kwargs)

def is_owner(user):
    return bool(user and str(user.get("id")) in OWNER_IDS)

def answer_callback(callback_id, text):
    try:
        api("answerCallbackQuery", callback_query_id=callback_id, text=text)
    except Exception as error:
        print("Callback answer error:", error)

def preview_keyboard(draft_id):
    return {"inline_keyboard": [
        [
            {"text": "✅ Опубликовать", "callback_data": f"pub:{draft_id}"},
            {"text": "❌ Удалить", "callback_data": f"del:{draft_id}"},
        ],
        [{"text": "✏️ Изменить", "callback_data": f"edit:{draft_id}"}],
    ]}

def format_post(headline, body):
    footer = f'<a href="{html.escape(core.FOOTER_URL, quote=True)}">{html.escape(core.FOOTER_TEXT)}</a>'
    return f"<b>{html.escape(headline)}</b>\n\n{html.escape(body)}\n\n{footer}"

def create_preview(chat_id, headline, body, photo=None):
    draft_id = uuid.uuid4().hex[:12]
    text = format_post(headline, body)
    keyboard = preview_keyboard(draft_id)
    if photo:
        result = api("sendPhoto", chat_id=chat_id, photo=photo, caption=text,
                     parse_mode="HTML", reply_markup=keyboard)
        message_id = result["message_id"]
        has_photo = True
    else:
        result = api("sendMessage", chat_id=chat_id, text=text,
                     parse_mode="HTML", reply_markup=keyboard,
                     disable_web_page_preview=True)
        message_id = result["message_id"]
        has_photo = False
    data = load_data()
    data["drafts"][draft_id] = {
        "chat_id": chat_id, "message_id": message_id, "photo": has_photo,
        "created": time.time()
    }
    save_data(data)
    return draft_id

def process_submission(chat_id, user_id):
    data = load_data()
    submission = data["submissions"].pop(str(user_id), None)
    save_data(data)
    if not submission or not submission.get("text", "").strip():
        send(chat_id, "Добавь текст новости или ссылку вместе с описанием, затем нажми «Готово».")
        return
    prompt = (
        "Ты редактор Telegram-канала TIMNEWS о Roblox. Перепиши предложенный материал "
        "по-русски в 2–4 коротких предложениях. Не выдумывай факты и не добавляй "
        "неподтверждённые сведения. Если это только ссылка без содержания, честно "
        "попроси редактора проверить материал вручную и не придумывай подробности. "
        "Верни только JSON: {\\"headline\\":\\"заголовок до 90 символов\\","
        "\\"body\\":\\"текст до 600 символов\\"}.\n\nМатериал:\n"
        + submission["text"][:5000]
    )
    try:
        result = core.gemini_json(prompt)
        headline = str(result.get("headline", "")).strip()
        body = str(result.get("body", "")).strip()
        if not headline or not body:
            raise ValueError("Пустой ответ редактора")
        create_preview(chat_id, headline, body, submission.get("photo"))
        send(chat_id, "Готово! Проверь черновик выше. Он появится в канале только после нажатия «Опубликовать».")
    except Exception as error:
        print("Submission processing error:", error)
        send(chat_id, "Не получилось обработать материал. Проверь текст и попробуй ещё раз.")

def handle_callback(callback):
    user = callback.get("from")
    message = callback.get("message") or {}
    chat = message.get("chat") or {}
    user_id = str(user.get("id")) if user else ""
    if not is_owner(user) or chat.get("type") != "private":
        answer_callback(callback["id"], "Нет доступа.")
        return
    payload = callback.get("data", "")
    if payload == "noop":
        answer_callback(callback["id"], "Уже обработано.")
        return
    try:
        action, draft_id = payload.split(":", 1)
    except ValueError:
        answer_callback(callback["id"], "Неизвестная команда.")
        return
    # Also accept the older review-button callback format.
    action = {"ok": "pub", "no": "del", "ed": "edit"}.get(action, action)
    chat_id = chat.get("id")
    message_id = message.get("message_id")
    if action == "edit":
        data = load_data()
        data["editing"][user_id] = {
            "chat_id": chat_id, "message_id": message_id,
            "photo": bool(message.get("photo")), "draft_id": draft_id
        }
        save_data(data)
        answer_callback(callback["id"], "Жду новый текст.")
        send(chat_id, "Отправь новый текст поста: первая строка — заголовок, ниже — текст. Фото останется прежним.")
        return
    if action == "pub":
        try:
            api("copyMessage", chat_id=CHANNEL_ID, from_chat_id=chat_id, message_id=message_id)
            answer_callback(callback["id"], "Опубликовано!")
            api("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                reply_markup={"inline_keyboard": [[{"text": "✅ Опубликовано", "callback_data": "noop"}]]})
            data = load_data()
            data["drafts"].pop(draft_id, None)
            save_data(data)
        except Exception as error:
            print("Publish error:", error)
            answer_callback(callback["id"], "Не удалось опубликовать. Попробуй ещё раз.")
        return
    if action == "del":
        try:
            api("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                reply_markup={"inline_keyboard": [[{"text": "🗑 Удалено", "callback_data": "noop"}]]})
            data = load_data()
            data["drafts"].pop(draft_id, None)
            save_data(data)
            answer_callback(callback["id"], "Черновик удалён.")
        except Exception as error:
            print("Delete error:", error)
            answer_callback(callback["id"], "Не удалось удалить.")
        return
    answer_callback(callback["id"], "Неизвестная команда.")

def handle_message(message):
    user = message.get("from")
    chat = message.get("chat") or {}
    if not is_owner(user) or chat.get("type") != "private":
        return
    chat_id = chat["id"]
    user_id = str(user["id"])
    text = (message.get("text") or message.get("caption") or "").strip()
    data = load_data()

    editing = data["editing"].get(user_id)
    if editing and text and not text.startswith("/"):
        lines = text.splitlines()
        headline = lines[0].strip()
        body = "\n".join(lines[1:]).strip()
        if not headline or not body:
            send(chat_id, "Нужно минимум две части: первая строка — заголовок, ниже — текст.")
            return
        formatted = format_post(headline, body)
        try:
            method = "editMessageCaption" if editing["photo"] else "editMessageText"
            field = "caption" if editing["photo"] else "text"
            api(method, chat_id=editing["chat_id"], message_id=editing["message_id"],
                **{field: formatted}, parse_mode="HTML", reply_markup=preview_keyboard(editing["draft_id"]))
            data["editing"].pop(user_id, None)
            save_data(data)
            send(chat_id, "Черновик изменён. Проверь его и нажми «Опубликовать».")
        except Exception as error:
            print("Edit error:", error)
            send(chat_id, "Не удалось изменить этот черновик. Попробуй отправить текст ещё раз.")
        return

    if text in ("/start", "/menu", "Меню"):
        send(chat_id, "TIMNEWS — панель управления. Доступ только у владельцев.", reply_markup=MENU)
        return
    if text in ("/cancel", "Отмена"):
        data["submissions"].pop(user_id, None)
        data["editing"].pop(user_id, None)
        save_data(data)
        send(chat_id, "Действие отменено.", reply_markup=MENU)
        return
    if text == "➕ Предложить новость":
        data["submissions"][user_id] = {"text": "", "photo": None}
        save_data(data)
        send(chat_id, "Пришли текст новости или ссылку с описанием. Можно добавить одно фото. Когда закончишь, нажми «Готово».",
             reply_markup={"keyboard": [[{"text": "Готово"}], [{"text": "Отмена"}]], "resize_keyboard": True})
        return
    if text == "Отмена":
        data["submissions"].pop(user_id, None)
        save_data(data)
        send(chat_id, "Предложение отменено.", reply_markup=MENU)
        return
    if text == "Готово" or text == "/done":
        process_submission(chat_id, user_id)
        send(chat_id, "Панель управления:", reply_markup=MENU)
        return
    if text == "🗂 Черновики":
        drafts = data["drafts"]
        if not drafts:
            send(chat_id, "Сейчас нет сохранённых черновиков.", reply_markup=MENU)
        else:
            send(chat_id, f"Ожидают решения черновиков: {len(drafts)}. Найди их сообщения выше и используй кнопки под ними.", reply_markup=MENU)
        return
    if text == "⚙️ Настройки":
        send(chat_id, "Автоматический поиск новостей продолжает работать через GitHub Actions. Настройки расписания и режима публикации пока меняются в GitHub, а не в этом меню.", reply_markup=MENU)
        return

    submission = data["submissions"].get(user_id)
    if submission:
        photo = message.get("photo")
        if photo:
            submission["photo"] = photo[-1]["file_id"]
        if text:
            submission["text"] = (submission.get("text", "") + "\n" + text).strip()
        data["submissions"][user_id] = submission
        save_data(data)
        send(chat_id, "Принято. Можешь добавить ещё текст или нажать «Готово».")
        return

    if text.startswith("/"):
        send(chat_id, "Используй меню ниже.", reply_markup=MENU)

def main():
    print("TIMNEWS control bot started. Owners:", len(OWNER_IDS))
    try:
        api("deleteWebhook", drop_pending_updates=False)
    except Exception as error:
        print("Webhook cleanup warning:", error)
    offset = None
    while True:
        try:
            params = {"timeout": 25, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            response = requests.get(f"{API}/getUpdates", params=params, timeout=35)
            response.raise_for_status()
            payload = response.json()
            if not payload.get("ok"):
                raise RuntimeError(payload.get("description", "getUpdates failed"))
            for update in payload.get("result", []):
                offset = update["update_id"] + 1
                try:
                    if "callback_query" in update:
                        handle_callback(update["callback_query"])
                    elif "message" in update:
                        handle_message(update["message"])
                except Exception as error:
                    print("Update handling error:", error)
        except Exception as error:
            print("Polling error:", error)
            time.sleep(5)

if __name__ == "__main__":
    main()
