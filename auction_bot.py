"""
Автопокупка лотов по 1 шт. с лимитом цены (EasyOCR).

Запуск:
    python auction_bot.py test   - только проверка чтения цен (ничего не покупает)
    python auction_bot.py        - боевой режим

Аварийная остановка: резко отведите мышь в ЛЕВЫЙ ВЕРХНИЙ угол экрана.
"""
import re
import sys
import threading
import time

import easyocr
import numpy as np
import pyautogui
import pyperclip
from PIL import Image

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.05

# ================= НАСТРОЙКИ =================
# название: (сколько штук нужно, МАКСИМАЛЬНАЯ цена выкупа за штуку, руб.)
ITEMS = {
    "Боевой набор": (5, 200_000),   # для пробы 5 штук, потом увеличьте
}
PAUSE_KEY = "p"               # клавиша паузы/продолжения (нужен pip install keyboard)
REFRESH_DELAY = 2.0           # пауза, если подходящих лотов нет
USE_GPU = False               # True, если есть видеокарта NVIDIA и установлен CUDA-torch
REFRESH_AFTER_BUY = True      # обновлять поиск после каждой покупки (список сам не обновляется)
SORT_CLICKS = 2               # сколько раз кликнуть по заголовку "Цена выкупа"
FILTERS_ONLY_AT_START = True  # True: галочку и сортировку нажать один раз в начале и всё
                              # False: повторять после каждого поиска (если игра сбрасывает фильтры)
FILTER_CHECKBOX_IMG = "filter_buyout.png"   # картинка галочки "С выкупом" (в выключенном виде)
SORT_HEADER_IMG = "sort_header.png"         # картинка заголовка "Цена выкупа"
RETYPE_NAME = False           # False: только жать кнопку "Поиск" (название вы вводите сами заранее)
APPLY_FILTERS_AT_START = False  # False: галочку "С выкупом" и сортировку вы делаете сами заранее
SEARCH_BAR_IMG = "search_bar.png"           # картинка "поле поиска + кнопка Поиск"
INPUT_METHOD = "paste"        # как вводить название: "paste" (Ctrl+V) или "type" (печать клавишами;
                              # нужен pip install keyboard). Если в поле ничего не появляется - попробуйте "type"

# ================= КООРДИНАТЫ (1920x1080, ПОДГОНИТЕ) =================
SEARCH_FIELD = (1237, 336)
SEARCH_BTN = (1343, 336)
SORT_HEADER = (1308, 372)      # заголовок колонки "Цена выкупа"
BUYOUT_CHECKBOX = (1285, 299)  # галочка "С выкупом"

ROW_FIRST_Y = 402             # центр первой строки списка
ROW_STEP = 37                 # шаг между строками
ROWS_VISIBLE = 10
ROW_CLICK_X = 1000

# (left, смещение_top_от_центра_строки, width, height)
PRICE_BOX = (1255, -14, 110, 28)   # колонка "Цена выкупа"
QTY_BOX = (900, -2, 26, 20)        # цифра количества на иконке

BUYOUT_IMG = "buyout_btn.png"      # скрин кнопки "Выкупить лот"
OK_IMG = "ok_button.png"           # скрин кнопки "Ок"
# =====================================================

print("Загружаю EasyOCR (при первом запуске скачает модель)...")
reader = easyocr.Reader(["ru", "en"], gpu=USE_GPU)   # ru нужен, чтобы слово "рублей" не читалось как цифры


paused = threading.Event()    # установлено = пауза


def toggle_pause():
    if paused.is_set():
        paused.clear()
        print(">>> ПРОДОЛЖАЮ")
    else:
        paused.set()
        print(">>> ПАУЗА (включится в ближайший безопасный момент). Ещё раз P - продолжить")


def wait_if_paused():
    """Вызывается только в безопасных местах - не посреди покупки."""
    announced = False
    while paused.is_set():
        if not announced:
            print("Пауза. Нажмите P, чтобы продолжить.")
            announced = True
        time.sleep(0.2)


def setup_hotkeys():
    try:
        import keyboard
    except ImportError:
        print("Пауза на клавишу не работает: выполните  pip install keyboard")
        return
    # suppress=True: сама буква P не уходит в игру (иначе она напечатается в поле поиска)
    keyboard.add_hotkey(PAUSE_KEY, toggle_pause, suppress=True)
    print(f"Пауза/продолжить: клавиша {PAUSE_KEY.upper()}")


def grab(box, row_y):
    left, dy, w, h = box
    return pyautogui.screenshot(region=(left, row_y + dy, w, h))


def _prep(img: Image.Image, k=4):
    img = img.convert("L").resize((img.width * k, img.height * k), Image.LANCZOS)
    return np.array(img)


def ocr_qty(img: Image.Image):
    """Цифра количества на иконке. Нет цифр -> None."""
    parts = reader.readtext(_prep(img), allowlist="0123456789", detail=0)
    digits = "".join(parts)
    return int(digits) if digits else None


def ocr_price_text(img: Image.Image):
    """Весь текст ячейки цены, например '1 589 рублей'."""
    return " ".join(reader.readtext(_prep(img), detail=0)).strip()


def parse_price(text):
    """Берём число в начале строки: '1 589 рублей' -> 1589, '---' -> None."""
    m = re.match(r"\s*(\d[\d\s]*)", text)
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(1))
    return int(digits) if digits else None


def read_row(row_y):
    """(количество, цена выкупа). Нет цифры на иконке = 1 шт."""
    price = parse_price(ocr_price_text(grab(PRICE_BOX, row_y)))
    qty = ocr_qty(grab(QTY_BOX, row_y))
    return (qty if qty else 1), price


def find_image(path, timeout=3.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            pos = pyautogui.locateCenterOnScreen(path, confidence=0.8)
            if pos:
                return pos
        except pyautogui.ImageNotFoundException:
            pass
        time.sleep(0.1)
    return None


def click(x, y=None):
    """Клик 'как человек': плавно подвести мышь, подождать, нажать и отпустить с паузой.
    Игры часто игнорируют мгновенные клики pyautogui."""
    if y is None:
        x, y = x
    pyautogui.moveTo(x, y, duration=0.15)
    time.sleep(0.1)
    pyautogui.mouseDown()
    time.sleep(0.08)
    pyautogui.mouseUp()
    time.sleep(0.1)


def locate(path, confidence=0.85):
    try:
        return pyautogui.locateOnScreen(path, confidence=confidence)
    except pyautogui.ImageNotFoundException:
        return None


def search_positions():
    """Координаты поля и кнопки 'Поиск': по картинке, иначе по запасным координатам."""
    box = locate(SEARCH_BAR_IMG, 0.8)
    if box:
        y = box.top + box.height / 2
        return (box.left + box.width * 0.31, y), (box.left + box.width * 0.77, y)
    print("Строка поиска не найдена по картинке - использую запасные координаты.")
    return SEARCH_FIELD, SEARCH_BTN


def type_text(name):
    if INPUT_METHOD == "type":
        import keyboard
        keyboard.write(name, delay=0.04)
    else:
        pyperclip.copy(name)
        time.sleep(0.05)
        pyautogui.hotkey("ctrl", "v")


def search_with_typing(name):
    """Стираем название, вводим заново, жмём 'Поиск'."""
    field, btn = search_positions()
    click(field)
    pyautogui.hotkey("ctrl", "a")
    pyautogui.press("end")
    pyautogui.press("backspace", presses=40, interval=0.01)   # стираем всё, что есть
    time.sleep(0.2)
    type_text(name)
    time.sleep(0.3)
    click(btn)
    time.sleep(0.9)                       # ждём загрузки списка


def search(name):
    """Обновление списка. По умолчанию - только нажатие кнопки 'Поиск'."""
    if RETYPE_NAME:
        search_with_typing(name)
        return
    _, btn = search_positions()
    click(btn)
    time.sleep(0.9)                       # ждём загрузки списка


def checkbox_pos():
    box = locate(FILTER_CHECKBOX_IMG, 0.9)
    return (box.left + 16, box.top + box.height / 2) if box else None


def header_pos():
    hdr = locate(SORT_HEADER_IMG, 0.8)
    return pyautogui.center(hdr) if hdr else None


def apply_filters():
    """Ставит галочку 'С выкупом' и сортирует по цене выкупа."""
    # 1. Галочка. Картинка - ВЫКЛЮЧЕННАЯ галочка: нашли - значит надо включить.
    pos = checkbox_pos()
    if pos:
        click(pos)
        time.sleep(0.4)
        _, btn = search_positions()
        click(btn)                        # применяем фильтр
        time.sleep(0.9)
    else:
        print("Галочка 'С выкупом': уже стоит или не найдена на экране - пропускаю.")

    # 2. Сортировка по цене выкупа
    pos = header_pos()
    if not pos:
        print("Заголовок 'Цена выкупа' не найден по картинке - кликаю по запасным координатам.")
        pos = SORT_HEADER
    for _ in range(SORT_CLICKS):
        click(pos)
        time.sleep(0.7)


def show_points():
    """Двигает мышь по всем целям - видно, куда скрипт собирается кликать. Ничего не нажимает."""
    print("Переключитесь в игру, старт через 5 секунд...")
    time.sleep(5)
    field, btn = search_positions()
    targets = [
        ("поле поиска", field),
        ("кнопка 'Поиск'", btn),
        ("галочка 'С выкупом' (None = уже стоит/не найдена)", checkbox_pos()),
        ("заголовок 'Цена выкупа'", header_pos()),
    ]
    for label, pos in targets:
        print(label, "->", pos)
        if pos:
            pyautogui.moveTo(pos[0], pos[1], duration=0.6)
            time.sleep(2)


def refresh(name):
    """Обновление списка: ввод названия заново + (по желанию) фильтры."""
    search(name)
    if not FILTERS_ONLY_AT_START:
        apply_filters()


def try_buy_one(max_price):
    for i in range(ROWS_VISIBLE):
        wait_if_paused()
        row_y = ROW_FIRST_Y + i * ROW_STEP
        qty, price = read_row(row_y)
        if price is None:
            continue
        if qty == 1 and price <= max_price:
            click(ROW_CLICK_X, row_y)
            btn = find_image(BUYOUT_IMG, timeout=1.5)
            if not btn:
                return False
            click(btn)
            ok = find_image(OK_IMG, timeout=4)
            if ok:
                click(ok)
                return True
            return False
    return False


def run(name, target, max_price):
    bought = 0
    search(name)
    if APPLY_FILTERS_AT_START:
        apply_filters()
    while bought < target:
        wait_if_paused()
        if try_buy_one(max_price):
            bought += 1
            print(f"{name}: {bought}/{target}")
            if REFRESH_AFTER_BUY and bought < target:
                refresh(name)
        else:
            time.sleep(REFRESH_DELAY)
            refresh(name)
    print(f"{name}: готово ({bought} шт.)")


def calibration():
    """Сохраняет кадры и печатает, что прочитано. Ничего не покупает."""
    print("Откройте аукцион с результатами поиска. Старт через 5 секунд...")
    time.sleep(5)
    for i in range(ROWS_VISIBLE):
        row_y = ROW_FIRST_Y + i * ROW_STEP
        grab(PRICE_BOX, row_y).save(f"debug_price_{i}.png")
        grab(QTY_BOX, row_y).save(f"debug_qty_{i}.png")
        raw = ocr_price_text(grab(PRICE_BOX, row_y))
        qty = ocr_qty(grab(QTY_BOX, row_y)) or 1
        print(f"строка {i + 1}: текст цены={raw!r} -> цена={parse_price(raw)}, количество={qty}")
    print("Сверьте с экраном. Кадры сохранены как debug_*.png")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        calibration()
    elif len(sys.argv) > 1 and sys.argv[1] == "points":
        show_points()
    elif len(sys.argv) > 1 and sys.argv[1] == "input":
        print("Откройте аукцион. Старт через 5 секунд...")
        time.sleep(5)
        search(next(iter(ITEMS)))          # только ввод названия и поиск, без покупок
    else:
        setup_hotkeys()
        print("Переключитесь в игру, старт через 5 секунд...")
        time.sleep(5)
        for name, (target, max_price) in ITEMS.items():
            run(name, target, max_price)
