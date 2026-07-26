# meta developer: @your_username

import asyncio
import logging
import random

from herokutl.types import Message
from herokutl.errors import FloodWaitError
from .. import loader, utils

logger = logging.getLogger(__name__)

BOT_USERNAME = "Rpguniverse_bot"
GARDEN_CMD = "Мистический Сад"

# Кнопки которые пропускаем
SKIP_KEYWORDS = ["заблокировано", "открыть грядку", "инвентарь", "слияние",
                 "коллекция", "назад", "улучшить", "ускорить"]


@loader.tds
class StellarGardenMod(loader.Module):
    """🌸 Автосад в @Rpguniverse_bot"""

    strings = {"name": "StellarGarden"}
    strings_ru = strings

    def __init__(self):
        self.active = False
        self._task = None
        self._status_msg = None
        self._garden_msg_id = None

        self.config = loader.ModuleConfig(
            loader.ConfigValue(
                "check_interval",
                60,
                "Интервал проверки сада (сек) когда всё растёт",
                validator=loader.validators.Integer(minimum=10, maximum=3600),
            ),
        )

    async def on_unload(self):
        self.active = False
        if self._task:
            self._task.cancel()

    @loader.command(ru_doc="Запустить автосад")
    async def gstart(self, message: Message):
        """Start garden"""
        if self.active:
            await utils.answer(message, "<b>[Сад]</b> ⚠️ Уже запущен")
            return

        self.active = True
        self._status_msg = await utils.answer(message, "<b>[Сад]</b> 🌸 Запускаю...")
        self._task = asyncio.ensure_future(self._loop(message.client, message.chat_id))

    @loader.command(ru_doc="Остановить автосад")
    async def gstop(self, message: Message):
        """Stop garden"""
        if not self.active:
            await utils.answer(message, "<b>[Сад]</b> Не запущен")
            return

        self.active = False
        if self._task:
            self._task.cancel()
        await utils.answer(message, "<b>[Сад]</b> 🛑 Остановлен")

    # ──────────────────────────────────────────────
    # Цикл
    # ──────────────────────────────────────────────

    async def _loop(self, client, chat_id):
        while self.active:
            try:
                await self._tick(client, chat_id)
            except asyncio.CancelledError:
                break
            except FloodWaitError as e:
                await self._status(client, chat_id, f"⏳ FloodWait {e.seconds}с...")
                await asyncio.sleep(e.seconds + 2)
            except Exception as e:
                logger.exception("Garden error")
                await self._status(client, chat_id, f"⚠️ {str(e)[:60]}")
                await asyncio.sleep(10)

    async def _tick(self, client, chat_id):
        # Пишем "Мистический Сад" — открываем главный экран сада
        await client.send_message(BOT_USERNAME, GARDEN_CMD)
        await asyncio.sleep(2.5)

        garden_msg = await self._get_last_bot_msg(client)
        if not garden_msg or not garden_msg.buttons:
            await self._status(client, chat_id, "❌ Нет ответа от бота")
            await asyncio.sleep(10)
            return

        # Запоминаем ID сообщения сада
        self._garden_msg_id = garden_msg.id

        # ── Листаем ВСЕ страницы и обрабатываем каждую сразу ──
        total_ready = 0
        total_empty = 0
        total_growing = 0
        visited_pages = set()

        while self.active:
            msg = await self._get_last_bot_msg(client)
            if not msg or not msg.buttons:
                break

            # Текущая страница
            page_key = ""
            for row in msg.buttons:
                for btn in row:
                    if "·" in btn.text and "/" in btn.text:
                        page_key = btn.text.strip()

            if page_key in visited_pages:
                break
            visited_pages.add(page_key)

            await self._status(client, chat_id, f"🌸 Проверяю страницу {page_key}...")

            # Классифицируем кнопки ТЕКУЩЕЙ страницы
            ready_btns = []
            empty_btns = []

            for row in msg.buttons:
                for btn in row:
                    t = btn.text
                    if any(s in t.lower() for s in SKIP_KEYWORDS):
                        continue
                    if "·" in t and "/" in t:
                        continue
                    if t.startswith("✅"):
                        ready_btns.append(btn)
                    elif "пусто" in t.lower():
                        empty_btns.append(btn)
                    elif "%" in t:
                        total_growing += 1

            # Сразу собираем готовые на ЭТОЙ странице
            for btn in ready_btns:
                if not self.active:
                    return
                await self._collect_flower(client, chat_id, btn, None)
                total_ready += 1
                await asyncio.sleep(2.0)

            # Сразу сажаем в пустые на ЭТОЙ странице
            for btn in empty_btns:
                if not self.active:
                    return
                await self._plant_flower(client, chat_id, btn, None)
                total_empty += 1
                await asyncio.sleep(2.0)

            # После collect/plant берём свежее сообщение и листаем дальше
            msg = await self._get_last_bot_msg(client)
            if not msg:
                break

            next_btn = self._find_btn(msg, "▶")
            if not next_btn:
                break
            try:
                await next_btn.click()
                await asyncio.sleep(1.5)
            except Exception:
                break

        # ── Если нигде ничего не было — ждём созревания ──
        if total_ready == 0 and total_empty == 0 and total_growing > 0:
            await self._status(
                client, chat_id,
                f"⏳ Всё растёт ({total_growing} грядок). Жду уведомления..."
            )
            await self._wait_for_ripe(client, chat_id)
            return

        await self._status(client, chat_id, f"✅ Готово! Собрано: {total_ready} | Посажено: {total_empty}")
        await asyncio.sleep(3)

    async def _collect_flower(self, client, chat_id, bed_btn, garden_msg):
        """Нажать на готовую грядку → нажать 'Собрать урожай'"""
        flower_name = bed_btn.text.replace("✅", "").strip()
        await self._status(client, chat_id, f"🌾 Собираю: {flower_name}...")

        try:
            await bed_btn.click()
            await asyncio.sleep(2.0)
        except Exception as e:
            logger.warning(f"Bed click error: {e}")
            return

        # Получаем страницу грядки
        bed_msg = await self._get_last_bot_msg(client)
        if not bed_msg:
            return

        # Ищем кнопку "Собрать урожай"
        collect_btn = self._find_btn(bed_msg, "собрать урожай")
        if not collect_btn:
            logger.warning("Кнопка 'Собрать урожай' не найдена")
            await self._click_back(bed_msg)
            return

        try:
            await collect_btn.click()
            await asyncio.sleep(1.5)
            await self._status(client, chat_id, f"✅ Собрано: {flower_name}")
        except Exception as e:
            logger.warning(f"Collect click error: {e}")

    async def _plant_flower(self, client, chat_id, bed_btn, garden_msg):
        """Нажать на пустую грядку → нажать 'Посадить семя' → выбрать рандомный цветок"""
        await self._status(client, chat_id, "🌱 Сажаю семя...")

        try:
            await bed_btn.click()
            await asyncio.sleep(2.0)
        except Exception as e:
            logger.warning(f"Empty bed click error: {e}")
            return

        # Получаем страницу пустой грядки
        bed_msg = await self._get_last_bot_msg(client)
        if not bed_msg:
            return

        # Ищем кнопку "Посадить семя"
        plant_btn = self._find_btn(bed_msg, "посадить семя")
        if not plant_btn:
            logger.warning("Кнопка 'Посадить семя' не найдена")
            await self._click_back(bed_msg)
            return

        try:
            await plant_btn.click()
            await asyncio.sleep(2.0)
        except Exception as e:
            logger.warning(f"Plant btn click error: {e}")
            return

        # ── Считаем сколько всего страниц семян ──
        seed_msg = await self._get_last_bot_msg(client)
        if not seed_msg or not seed_msg.buttons:
            return

        # Узнаём общее кол-во страниц из текста "· 1/5 ·"
        total_pages = 1
        for row in seed_msg.buttons:
            for btn in row:
                if "·" in btn.text and "/" in btn.text:
                    try:
                        total_pages = int(btn.text.strip().split("/")[1].split("·")[0].strip())
                    except Exception:
                        pass

        # Выбираем рандомную страницу
        target_page = random.randint(1, total_pages)

        # Листаем до нужной страницы
        for _ in range(target_page - 1):
            msg = await self._get_last_bot_msg(client)
            next_btn = self._find_btn(msg, "▶") if msg else None
            if not next_btn:
                break
            try:
                await next_btn.click()
                await asyncio.sleep(1.5)
            except Exception:
                break

        # Берём свежее сообщение на нужной странице
        seed_msg = await self._get_last_bot_msg(client)
        if not seed_msg or not seed_msg.buttons:
            return

        # Собираем семена с ЭТОЙ страницы и сразу кликаем
        seed_btns = []
        for row in seed_msg.buttons:
            for btn in row:
                t = btn.text
                if "—" in t and "✨" in t and "назад" not in t.lower() and "·" not in t:
                    seed_btns.append(btn)

        if not seed_btns:
            logger.warning("Нет семян на странице")
            await self._click_back(seed_msg)
            return

        # Кликаем рандомное семя СРАЗУ пока кнопки свежие
        chosen = random.choice(seed_btns)
        seed_name = chosen.text.split("—")[0].strip()
        await self._status(client, chat_id, f"🌱 Сажаю: {seed_name}...")

        try:
            await chosen.click()
            await asyncio.sleep(1.5)
            await self._status(client, chat_id, f"✅ Посажено: {seed_name}")
        except Exception as e:
            logger.warning(f"Seed click error: {e}")

    # ──────────────────────────────────────────────
    # Хелперы
    # ──────────────────────────────────────────────

    async def _wait_for_ripe(self, client, chat_id):
        """Ждём сообщение о созревании — не спамим боту"""
        last_id = self._garden_msg_id or 0
        while self.active:
            await asyncio.sleep(15)
            try:
                msgs = await client.get_messages(BOT_USERNAME, limit=5)
            except Exception:
                continue
            for msg in msgs:
                if msg.id <= last_id:
                    continue
                text = msg.text or msg.raw_text or ""
                if "созрело" in text.lower():
                    await self._status(client, chat_id, "🌸 Цветок созрел! Иду собирать...")
                    return

    async def _get_last_bot_msg(self, client):
        try:
            msgs = await client.get_messages(BOT_USERNAME, limit=1)
            return msgs[0] if msgs else None
        except Exception:
            return None

    def _find_btn(self, message, text: str):
        if not message or not message.buttons:
            return None
        for row in message.buttons:
            for btn in row:
                if text.lower() in btn.text.lower():
                    return btn
        return None

    async def _click_back(self, message):
        back = self._find_btn(message, "назад")
        if back:
            try:
                await back.click()
            except Exception:
                pass

    async def _status(self, client, chat_id, text: str):
        if not self._status_msg:
            return
        try:
            await client.edit_message(
                chat_id, self._status_msg.id,
                f"<b>[Сад]</b> {text}",
            )
        except Exception:
            pass