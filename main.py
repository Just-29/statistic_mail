# Скрипт Selenium для автоматизации скачивания отчетов с почты

import json
import logging
import os
import shutil
import subprocess
import time
import traceback
from calendar import monthrange
from datetime import date, datetime, timedelta
from pathlib import Path

from selenium import webdriver
from selenium.common.exceptions import TimeoutException
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from config import (
    BASE_DIR,
    CHROME_PATH,
    DOWNLOAD_DIR,
    DRIVER_PATH,
    DRIVER_LOG_PATH,
    EMAIL,
    LOG_DIR,
    MAX_PERIOD_ATTEMPTS,
    MONTHS_PER_REPORT,
    PASSWORD,
    PROGRESS_STUCK_SECONDS,
    PROGRESS_TIMEOUT,
    RECEIVED_LOG,
    REPORT_EMAIL,
    REPORT_MONTHS,
)

STATS_URL = "https://otpravka.pochta.ru/statistics#/statistics-overall"
DATE_FMT = "%d.%m.%Y"
CREATE_REPORT_BTN = (
    By.XPATH,
    '//div[contains(@class,"stats-map__more")]//span[contains(@class,"text-button") and contains(., "Создать подробный отчёт")]',
)
EMAIL_POPUP_FORM = (By.CSS_SELECTOR, 'form[name="nameListForm"]')
EMAIL_POPUP_INPUT = (By.CSS_SELECTOR, 'form[name="nameListForm"] input#email')
EMAIL_POPUP_SEND = (
    By.XPATH,
    '//form[@name="nameListForm"]//button[.//span[contains(., "Отправить отчёт")]]',
)
CANCEL_REPORT_BTN = (
    By.XPATH,
    '//a[contains(@class,"reports__load") and contains(normalize-space(.), "Отменить")]',
)
MONTH_NAMES = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)

logger = logging.getLogger("statistic_mail")


class ReportProgressTimeout(Exception):
    def __init__(self, last_pct):
        self.last_pct = last_pct
        super().__init__(f"Отчёт не готов, последний прогресс: {last_pct}%")


class DownloadTimeout(Exception):
    pass


def setup_logging() -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = LOG_DIR / f"run_{run_id}.log"
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    formatter = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%H:%M:%S")
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.info("Лог файл: %s", log_file)
    return log_file


def month_label(year: int, month_index: int) -> str:
    return f"{MONTH_NAMES[month_index]} {year}"


def dump_debug(driver, stage: str, hint: str = "") -> Path | None:
    """Скриншот + состояние календарей/полей, чтобы понять сбой без догадок."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        screenshot = LOG_DIR / f"{stamp}_{stage}.png"
        report_path = LOG_DIR / f"{stamp}_{stage}.txt"
        try:
            driver.save_screenshot(str(screenshot))
        except Exception as exc:
            logger.warning("Не удалось сохранить скриншот: %s", exc)
            screenshot = None

        try:
            current_url = driver.current_url
        except Exception:
            current_url = "?"
        lines = [
            f"stage: {stage}",
            f"url: {current_url}",
            f"hint: {hint}" if hint else "",
        ]
        try:
            start_val, end_val = current_input_dates(driver)
            lines.append(f"input startDate={start_val!r} endDate={end_val!r}")
        except Exception as exc:
            lines.append(f"input dates: ошибка чтения ({exc})")

        loaders = driver.find_elements(By.CSS_SELECTOR, "div.loader")
        loader_parts = [
            f"displayed={el.is_displayed()} class={el.get_attribute('class')!r}" for el in loaders
        ]
        lines.append("loaders: " + (", ".join(loader_parts) if loader_parts else "нет"))

        calendars = driver.find_elements(By.CSS_SELECTOR, ".pika-single")
        lines.append(f"pikaday count={len(calendars)}")
        for i, calendar in enumerate(calendars):
            classes = calendar.get_attribute("class")
            try:
                year, month = calendar_month_year(calendar)
                title = month_label(year, month)
            except Exception:
                title = "не прочитан"
            prev_btns = calendar.find_elements(By.CSS_SELECTOR, ".pika-prev")
            next_btns = calendar.find_elements(By.CSS_SELECTOR, ".pika-next")
            prev_state = [
                f"class={b.get_attribute('class')!r} displayed={b.is_displayed()}" for b in prev_btns
            ]
            next_state = [
                f"class={b.get_attribute('class')!r} displayed={b.is_displayed()}" for b in next_btns
            ]
            lines.append(
                f"  [{i}] class={classes!r} displayed={calendar.is_displayed()} "
                f"month={title} prev={prev_state} next={next_state}"
            )
            try:
                lines.append(f"      title_html={calendar.find_element(By.CSS_SELECTOR, '.pika-title').text!r}")
            except Exception:
                pass

        report_path.write_text("\n".join(line for line in lines if line), encoding="utf-8")
        logger.error("Диагностика сохранена: %s%s", report_path, f" и {screenshot}" if screenshot else "")
        logger.error("Состояние:\n%s", "\n".join(line for line in lines if line))
        return report_path
    except Exception:
        logger.exception("Не удалось снять диагностику на этапе %s", stage)
        return None


def add_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def report_windows(today: date, total_months: int, months_per_report: int) -> list[tuple[date, date]]:
    """Окна без пересечения: от сегодня назад, каждое не длиннее months_per_report."""
    count = max(1, (total_months + months_per_report - 1) // months_per_report)
    windows = []
    end = today
    for _ in range(count):
        start = add_months(end, -months_per_report)
        windows.append((start, end))
        end = start - timedelta(days=1)
    return windows


def fmt(day: date) -> str:
    return day.strftime(DATE_FMT)


def period_id(start: date, end: date) -> str:
    return f"{fmt(start)} — {fmt(end)}"


def load_received() -> dict:
    if not RECEIVED_LOG.exists():
        return {}
    try:
        return json.loads(RECEIVED_LOG.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        logger.warning("Не удалось прочитать %s, начинаем новый журнал", RECEIVED_LOG)
        return {}


def save_received(data: dict):
    RECEIVED_LOG.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def already_received_today(start: date, end: date) -> bool:
    day_key = date.today().isoformat()
    entries = load_received().get(day_key, [])
    wanted = period_id(start, end)
    return any(item.get("period") == wanted for item in entries)


def mark_received(start: date, end: date, file_path: Path):
    day_key = date.today().isoformat()
    data = load_received()
    data.setdefault(day_key, [])
    record = {
        "period": period_id(start, end),
        "file": str(file_path),
        "received_at": datetime.now().isoformat(timespec="seconds"),
    }
    data[day_key] = [item for item in data[day_key] if item.get("period") != record["period"]]
    data[day_key].append(record)
    save_received(data)
    line = f"{record['received_at']} | {day_key} | {record['period']} | {file_path.name}\n"
    (RECEIVED_LOG.with_suffix(".log")).open("a", encoding="utf-8").write(line)
    logger.info("Журнал: за %s получен отчёт %s (%s/3)", day_key, record["period"], len(data[day_key]))


def wait_clickable(wait: WebDriverWait, locator):
    return wait.until(EC.element_to_be_clickable(locator))


def wait_loader_gone(driver, wait: WebDriverWait):
    logger.debug("Ждём скрытия div.loader")
    wait.until(
        lambda d: all(not el.is_displayed() for el in d.find_elements(By.CSS_SELECTOR, "div.loader"))
    )


def current_input_dates(driver) -> tuple[str, str]:
    start_val = driver.find_element(By.NAME, "startDate").get_attribute("value")
    end_val = driver.find_element(By.NAME, "endDate").get_attribute("value")
    return start_val, end_val


def js_click(driver, element):
    driver.execute_script("arguments[0].click();", element)


def ensure_window(driver, preferred: str | None = None) -> str:
    """Возвращает на живое окно: вкладка скачивания часто закрывается сама."""
    handles = driver.window_handles
    if not handles:
        raise RuntimeError("Все окна браузера закрыты")
    target = preferred if preferred in handles else handles[0]
    try:
        if driver.current_window_handle != target:
            driver.switch_to.window(target)
    except Exception:
        driver.switch_to.window(target)
    return target


def pika_mousedown(driver, element):
    """Pikaday вешает prev/next/день на mousedown, не на click."""
    driver.execute_script(
        """
        const el = arguments[0];
        el.dispatchEvent(new MouseEvent('mousedown', {bubbles: true, cancelable: true, view: window}));
        el.dispatchEvent(new MouseEvent('mouseup', {bubbles: true, cancelable: true, view: window}));
        el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, view: window}));
        """,
        element,
    )


def set_pika_select(driver, calendar, css: str, value: str):
    driver.execute_script(
        """
        const calendar = arguments[0];
        const css = arguments[1];
        const value = arguments[2];
        const select = calendar.querySelector(css);
        select.value = value;
        select.dispatchEvent(new Event('change', {bubbles: true}));
        """,
        calendar,
        css,
        value,
    )


def try_click_skip(driver, timeout: int = 5):
    try:
        short_wait = WebDriverWait(driver, timeout)
        btn = short_wait.until(
            EC.element_to_be_clickable((By.XPATH, '//button[contains(., "Пропустить")]'))
        )
        btn.click()
        logger.info("Кнопка «Пропустить» нажата")
    except TimeoutException:
        logger.info("Кнопка «Пропустить» не появилась, продолжаем")


def set_dates_via_angular(driver, start: date, end: date) -> bool:
    """Ищет контроллер через $rootScope: .scope() на проде часто отключён."""
    result = driver.execute_script(
        """
        const startStr = arguments[0];
        const endStr = arguments[1];
        const toDate = (s) => {
            const [d, m, y] = s.split('.').map(Number);
            return new Date(y, m - 1, d);
        };
        const info = {
            ok: false,
            reason: '',
            angular: typeof angular !== 'undefined',
            injector: false,
            filterScope: false,
            pickerCount: 0,
            filterBefore: null,
            filterAfter: null,
            startVal: null,
            endVal: null
        };
        if (!info.angular) {
            info.reason = 'На странице нет window.angular';
            return info;
        }
        let injector = null;
        const roots = [];
        const startInput = document.querySelector('input[name="startDate"]');
        let climb = startInput;
        while (climb) {
            roots.push(climb);
            climb = climb.parentElement;
        }
        roots.push(document.body, document.documentElement);
        document.querySelectorAll('[ng-app], [data-ng-app], .ng-scope').forEach((node) => roots.push(node));
        info.ngScopeNodes = roots.length;
        for (const node of roots) {
            try {
                injector = angular.element(node).injector();
                if (injector) break;
            } catch (e) {}
        }
        if (!injector) {
            info.reason = 'Не найден Angular injector (debug info может быть выключен, но injector обычно есть)';
            return info;
        }
        info.injector = true;
        const $rootScope = injector.get('$rootScope');
        const stack = [$rootScope];
        let scope = null;
        let scanned = 0;
        while (stack.length) {
            const current = stack.pop();
            scanned += 1;
            if (current && current.filter && current.filter.startDate != null) {
                scope = current;
                break;
            }
            let child = current.$$childHead;
            while (child) {
                stack.push(child);
                child = child.$$nextSibling;
            }
        }
        info.scopesScanned = scanned;
        if (!scope) {
            info.reason = 'Не найден scope с filter.startDate. Контроллер статистики недоступен из $rootScope.';
            return info;
        }
        info.filterScope = true;
        info.filterBefore = {
            startDate: String(scope.filter.startDate),
            endDate: String(scope.filter.endDate)
        };
        const pickers = [];
        const seen = new Set();
        const collectPickers = (obj) => {
            if (!obj) return;
            if (typeof obj.setDate === 'function') {
                if (!seen.has(obj)) {
                    seen.add(obj);
                    pickers.push(obj);
                }
                return;
            }
            if (typeof obj !== 'object') return;
            Object.keys(obj).forEach((key) => {
                try { collectPickers(obj[key]); } catch (e) {}
            });
        };
        const walk = [$rootScope];
        while (walk.length) {
            const current = walk.pop();
            collectPickers(current.pikadayObject);
            let child = current.$$childHead;
            while (child) {
                walk.push(child);
                child = child.$$nextSibling;
            }
        }
        info.pickerCount = pickers.length;
        const startDate = toDate(startStr);
        const endDate = toDate(endStr);
        const apply = (fn) => {
            if (scope.$$phase) {
                fn();
            } else {
                scope.$apply(fn);
            }
        };
        apply(() => {
            scope.filter.startDate = startStr;
            scope.filter.endDate = endStr;
        });
        pickers.forEach((picker) => {
            const fieldName = picker._o && picker._o.field && picker._o.field.name;
            const value = fieldName === 'endDate' ? endDate : startDate;
            try {
                picker.setDate(value);
            } catch (e) {
                picker.setDate(value, true);
            }
        });
        info.filterAfter = {
            startDate: String(scope.filter.startDate),
            endDate: String(scope.filter.endDate)
        };
        info.startVal = document.querySelector('input[name="startDate"]').value;
        info.endVal = document.querySelector('input[name="endDate"]').value;
        info.ok = info.startVal === startStr && info.endVal === endStr;
        if (!info.ok) {
            info.reason = 'Модель/Pikaday обновлены, но input.value не совпал. '
                + 'Нужный: ' + startStr + ' — ' + endStr
                + ', факт: ' + info.startVal + ' — ' + info.endVal
                + ', pickerCount=' + info.pickerCount
                + '. Страница, скорее всего, перезаписывает дату из Pikaday, а не из ng-model.';
        }
        return info;
        """,
        fmt(start),
        fmt(end),
    )
    if not result:
        logger.warning("Angular: execute_script вернул пустой результат")
        return False
    if result.get("ok"):
        logger.info("Angular принял даты: %s — %s", result.get("startVal"), result.get("endVal"))
        return True
    logger.warning(
        "Angular не принял даты: %s | angular=%s injector=%s filterScope=%s "
        "pickerCount=%s filterBefore=%s filterAfter=%s input=%s — %s",
        result.get("reason"),
        result.get("angular"),
        result.get("injector"),
        result.get("filterScope"),
        result.get("pickerCount"),
        result.get("filterBefore"),
        result.get("filterAfter"),
        result.get("startVal"),
        result.get("endVal"),
    )
    return False


def visible_pikaday(driver):
    for el in driver.find_elements(By.CSS_SELECTOR, ".pika-single.is-bound"):
        classes = el.get_attribute("class") or ""
        if "is-hidden" in classes.split():
            continue
        if el.is_displayed():
            return el
    return None


def calendar_month_year(calendar) -> tuple[int, int]:
    month = int(calendar.find_element(By.CSS_SELECTOR, "select.pika-select-month").get_attribute("value"))
    year = int(calendar.find_element(By.CSS_SELECTOR, "select.pika-select-year").get_attribute("value"))
    return year, month


def button_disabled(button) -> bool:
    classes = (button.get_attribute("class") or "").split()
    aria = button.get_attribute("aria-disabled")
    return "is-disabled" in classes or "pika-prev-disabled" in classes or aria == "true"


def goto_month(driver, target: date):
    wanted = (target.year, target.month - 1)
    calendar = visible_pikaday(driver)
    if calendar is None:
        dump_debug(driver, "pikaday_closed", "Календарь закрылся до смены месяца")
        raise RuntimeError("Календарь Pikaday закрылся, пока листали месяц")

    logger.info("Ставим месяц через change у select: %s", month_label(*wanted))
    set_pika_select(driver, calendar, "select.pika-select-year", str(target.year))
    set_pika_select(driver, calendar, "select.pika-select-month", str(target.month - 1))
    time.sleep(0.2)
    calendar = visible_pikaday(driver)
    if calendar is not None and calendar_month_year(calendar) == wanted:
        logger.info("Нужный месяц открыт через select: %s", month_label(*wanted))
        return

    logger.info("Select не сменил месяц, листаем стрелками через mousedown")
    last = None
    stuck = 0
    for step in range(36):
        calendar = visible_pikaday(driver)
        if calendar is None:
            dump_debug(driver, "pikaday_closed", "Календарь закрылся во время листания месяца")
            raise RuntimeError("Календарь Pikaday закрылся, пока листали месяц")
        current = calendar_month_year(calendar)
        logger.info(
            "Календарь шаг %s: сейчас %s, нужно %s",
            step,
            month_label(*current),
            month_label(*wanted),
        )
        if current == wanted:
            logger.info("Нужный месяц открыт: %s", month_label(*wanted))
            return

        prev_btn = calendar.find_element(By.CSS_SELECTOR, ".pika-prev")
        next_btn = calendar.find_element(By.CSS_SELECTOR, ".pika-next")
        going_back = current > wanted
        arrow = prev_btn if going_back else next_btn
        direction = "prev" if going_back else "next"
        if button_disabled(arrow):
            hint = (
                f"Стрелка {direction} недоступна (class={arrow.get_attribute('class')!r}). "
                "Pikaday/disableDayFn не даёт уйти в этот месяц. "
                "Обычно так бывает, если конец периода слишком далеко от начала: "
                "сначала сдвинь endDate ближе, потом startDate."
            )
            dump_debug(driver, "month_arrow_disabled", hint)
            raise RuntimeError(hint)

        if last == current:
            stuck += 1
        else:
            stuck = 0
        last = current
        if stuck >= 3:
            hint = (
                f"Месяц не меняется после mousedown {direction}: остаётся {month_label(*current)}."
            )
            dump_debug(driver, "month_stuck", hint)
            raise RuntimeError(hint)

        logger.debug("mousedown %s (%s)", direction, arrow.get_attribute("class"))
        pika_mousedown(driver, arrow)
        time.sleep(0.2)

    hint = f"За 36 шагов не дошли до {month_label(*wanted)}"
    dump_debug(driver, "month_not_reached", hint)
    raise RuntimeError(hint)


def pick_day_in_calendar(driver, wait: WebDriverWait, trigger_id: str, input_name: str, target: date):
    wait_loader_gone(driver, wait)
    current_value = driver.find_element(By.NAME, input_name).get_attribute("value")
    logger.info("Поле %s сейчас %s, ставим %s (trigger=%s)", input_name, current_value, fmt(target), trigger_id)
    if current_value == fmt(target):
        logger.info("Поле %s уже содержит %s, пропускаем календарь", input_name, fmt(target))
        return

    js_click(driver, driver.find_element(By.ID, trigger_id))
    try:
        wait.until(lambda d: visible_pikaday(d) is not None)
    except TimeoutException:
        dump_debug(driver, f"no_calendar_{input_name}", f"После клика #{trigger_id} календарь не открылся")
        raise RuntimeError(f"Календарь не открылся по #{trigger_id}") from None

    calendar = visible_pikaday(driver)
    year, month = calendar_month_year(calendar)
    logger.info("Открыт календарь: %s", month_label(year, month))
    goto_month(driver, target)
    day_selector = (
        f'button.pika-day[data-pika-year="{target.year}"]'
        f'[data-pika-month="{target.month - 1}"][data-pika-day="{target.day}"]'
    )
    try:
        wait.until(lambda d: visible_pikaday(d) is not None and visible_pikaday(d).find_elements(By.CSS_SELECTOR, day_selector))
        day_btn = visible_pikaday(driver).find_element(By.CSS_SELECTOR, day_selector)
        logger.info(
            "Кликаем день %s (disabled=%s class=%s)",
            fmt(target),
            button_disabled(day_btn),
            day_btn.get_attribute("class"),
        )
        pika_mousedown(driver, day_btn)
        wait.until(lambda d: d.find_element(By.NAME, input_name).get_attribute("value") == fmt(target))
    except TimeoutException:
        actual = driver.find_element(By.NAME, input_name).get_attribute("value")
        hint = (
            f"Не удалось выбрать {fmt(target)} в {input_name}. "
            f"В поле осталось {actual!r}. "
            "Если день серый (is-disabled) — сайт режет диапазон (часто не больше 2 месяцев от второй даты)."
        )
        dump_debug(driver, f"pick_day_{input_name}", hint)
        raise RuntimeError(hint) from None
    wait_loader_gone(driver, wait)
    logger.info("Поле %s стало %s", input_name, driver.find_element(By.NAME, input_name).get_attribute("value"))


def set_dates(driver, wait: WebDriverWait, start: date, end: date):
    wait_loader_gone(driver, wait)
    current = current_input_dates(driver)
    logger.info("Текущие даты на странице: %s — %s; цель: %s — %s", current[0], current[1], fmt(start), fmt(end))
    if current == (fmt(start), fmt(end)):
        logger.info("Даты уже стоят: %s — %s", fmt(start), fmt(end))
        return

    if set_dates_via_angular(driver, start, end):
        wait_loader_gone(driver, wait)
        logger.info("Даты через Angular: %s — %s", fmt(start), fmt(end))
        return

    logger.info("Переключаемся на клики по Pikaday")
    try:
        pick_day_in_calendar(driver, wait, "datePickerTriggerEndDate", "endDate", end)
        pick_day_in_calendar(driver, wait, "datePickerTriggerStartDate", "startDate", start)
    except Exception:
        dump_debug(driver, "set_dates_failed", f"Цель была {fmt(start)} — {fmt(end)}")
        raise
    start_val, end_val = current_input_dates(driver)
    if start_val != fmt(start) or end_val != fmt(end):
        hint = f"После календаря в полях {start_val} — {end_val}, ждали {fmt(start)} — {fmt(end)}"
        dump_debug(driver, "dates_mismatch", hint)
        raise RuntimeError(hint)
    logger.info("Даты через календарь: %s — %s", start_val, end_val)


def report_meta_xpath(start: date, end: date) -> str:
    return (
        "//div[contains(@class,'reports__item')]"
        f"[.//span[contains(@class,'reports__meta') and contains(., '{fmt(start)}') and contains(., '{fmt(end)}')]]"
    )


def wait_stats_applied(driver, wait: WebDriverWait, start: date, end: date):
    """Ждём, пока график реально перестроится под выбранные даты."""
    wait_loader_gone(driver, wait)

    def title_matches(d):
        titles = d.find_elements(By.CSS_SELECTOR, ".stats__title")
        if not titles:
            return False
        text = titles[0].text.replace("\xa0", " ")
        return fmt(start) in text and fmt(end) in text

    try:
        wait.until(title_matches)
        logger.info("Шаг 1 ок: статистика показывает период %s — %s", fmt(start), fmt(end))
    except TimeoutException:
        actual = ""
        titles = driver.find_elements(By.CSS_SELECTOR, ".stats__title")
        if titles:
            actual = titles[0].text
        hint = f"Заголовок статистики не обновился. Ждали {fmt(start)} — {fmt(end)}, видели: {actual!r}"
        dump_debug(driver, "stats_not_applied", hint)
        raise RuntimeError(hint) from None


def click_create_detailed_report(driver, wait: WebDriverWait):
    """Ждём появления кнопки (ng-if) и вызываем nameListReport()."""
    wait_loader_gone(driver, wait)
    try:
        btn = wait.until(EC.visibility_of_element_located(CREATE_REPORT_BTN))
    except TimeoutException:
        hint = (
            "Кнопка «Создать подробный отчёт» не появилась. "
            "Она в DOM только при !submitReportDisable && showDetailedReport(). "
            "Возможно даты ещё не применились или отчёт за этот период уже заказан."
        )
        dump_debug(driver, "no_create_button", hint)
        raise RuntimeError(hint) from None
    logger.info("Шаг 2: нажимаем «Создать подробный отчёт»")
    js_click(driver, btn)


def confirm_report_email_popup(driver, wait: WebDriverWait):
    try:
        email_input = wait.until(EC.visibility_of_element_located(EMAIL_POPUP_INPUT))
    except TimeoutException:
        hint = "Попап с почтой не открылся после «Создать подробный отчёт»"
        dump_debug(driver, "no_email_popup", hint)
        raise RuntimeError(hint) from None

    current = (email_input.get_attribute("value") or "").strip()
    logger.info("Шаг 3: попап открыт, почта в поле: %s", current or "(пусто)")
    if current != REPORT_EMAIL:
        email_input.clear()
        email_input.send_keys(REPORT_EMAIL)
        driver.execute_script(
            """
            const el = arguments[0];
            el.dispatchEvent(new Event('input', {bubbles: true}));
            el.dispatchEvent(new Event('change', {bubbles: true}));
            """,
            email_input,
        )
        logger.info("В попап подставлена почта %s", REPORT_EMAIL)

    send_btn = wait.until(EC.element_to_be_clickable(EMAIL_POPUP_SEND))
    js_click(driver, send_btn)
    logger.info("Шаг 3 ок: нажато «Отправить отчёт»")
    wait.until(EC.invisibility_of_element_located(EMAIL_POPUP_FORM))
    logger.info("Попап закрылся, отчёт ушёл на формирование")


def report_download_hrefs(driver, start: date, end: date) -> set[str]:
    links = driver.find_elements(
        By.XPATH,
        report_meta_xpath(start, end) + "//a[contains(@class,'reports__load')]",
    )
    return {el.get_attribute("href") for el in links if el.get_attribute("href")}


def visible_progress_bars(driver):
    return [
        el
        for el in driver.find_elements(By.CSS_SELECTOR, ".reports__progress")
        if el.is_displayed()
    ]


def progress_percent(driver) -> int | None:
    bars = visible_progress_bars(driver)
    if not bars:
        return None
    labels = bars[0].find_elements(By.CSS_SELECTOR, ".reports__percent")
    if not labels:
        return 0
    raw = (labels[0].text or "").strip().replace("%", "")
    try:
        return int(raw)
    except ValueError:
        return 0


def wait_report_progress_done(driver, wait: WebDriverWait):
    """Ждём полосу .reports__progress: появление, затем 100% или исчезновение."""
    logger.info("Шаг 4: ждём полосу загрузки отчёта (таймаут %sс, застревание %sс)", PROGRESS_TIMEOUT, PROGRESS_STUCK_SECONDS)
    try:
        wait.until(lambda d: bool(visible_progress_bars(d)))
    except TimeoutException:
        hint = "Полоса .reports__progress не появилась после отправки на почту"
        dump_debug(driver, "no_progress_bar", hint)
        raise ReportProgressTimeout(None) from None

    pct = progress_percent(driver)
    logger.info("Полоса загрузки появилась: %s%%", pct if pct is not None else "?")
    last_logged = None
    last_change = time.time()
    deadline = time.time() + PROGRESS_TIMEOUT
    while time.time() < deadline:
        if "exception" in (driver.current_url or ""):
            raise RuntimeError(f"Сайт ушёл на страницу ошибки: {driver.current_url}")
        pct = progress_percent(driver)
        if pct is None:
            logger.info("Шаг 4 ок: полоса загрузки исчезла (отчёт готов)")
            return
        if pct != last_logged:
            logger.info("Формирование отчёта: %s%%", pct)
            last_logged = pct
            last_change = time.time()
        if pct >= 100:
            logger.info("Шаг 4 ок: загрузка 100%%")
            return
        if time.time() - last_change >= PROGRESS_STUCK_SECONDS:
            logger.warning("Прогресс застыл на %s%% дольше %sс", last_logged, PROGRESS_STUCK_SECONDS)
            raise ReportProgressTimeout(last_logged)
        time.sleep(1)
    logger.warning("Полоса не дошла до 100%% за %sс, последний прогресс: %s%%", PROGRESS_TIMEOUT, last_logged)
    raise ReportProgressTimeout(last_logged)


def cancel_in_process_report(driver):
    buttons = [el for el in driver.find_elements(*CANCEL_REPORT_BTN) if el.is_displayed()]
    if not buttons:
        logger.warning("Кнопка «Отменить» не найдена, продолжаем с переходом на страницу")
        return
    logger.info("Нажимаем «Отменить» у незавершённого отчёта")
    js_click(driver, buttons[0])
    time.sleep(2)


def open_stats_page(driver, wait: WebDriverWait):
    logger.info("Открываем статистику через get")
    ensure_window(driver)
    driver.get(STATS_URL)
    if driver.find_elements(By.ID, "username"):
        logger.info("Сессия сбросилась, логинимся снова")
        user = wait.until(EC.presence_of_element_located((By.ID, "username")))
        user.clear()
        user.send_keys(EMAIL)
        wait_clickable(wait, (By.XPATH, '//button[contains(., "Далее")]')).click()
        wait.until(EC.presence_of_element_located((By.ID, "userpassword"))).send_keys(PASSWORD)
        wait_clickable(wait, (By.XPATH, '//button[contains(., "Войти")]')).click()
        try_click_skip(driver)
        driver.get(STATS_URL)
    wait.until(EC.presence_of_element_located((By.NAME, "startDate")))
    wait_loader_gone(driver, wait)


def wait_download_link(driver, wait: WebDriverWait, start: date, end: date, known_hrefs: set[str]):
    locator = (By.XPATH, report_meta_xpath(start, end) + "//a[contains(@class,'reports__load')]")
    logger.info(
        "Шаг 5: ждём новую ссылку «Скачать» %s — %s. Старые ссылки: %s",
        fmt(start),
        fmt(end),
        known_hrefs or "нет",
    )
    last_log = 0
    start_ts = time.time()

    def ready(d):
        nonlocal last_log
        elapsed = int(time.time() - start_ts)
        if elapsed - last_log >= 15:
            metas = [el.text for el in d.find_elements(By.CSS_SELECTOR, ".reports__meta")]
            logger.info("Отчёт ещё формируется... %sс. Список: %s", elapsed, metas or "(пусто)")
            last_log = elapsed
        if "exception" in (d.current_url or ""):
            raise RuntimeError(f"Сайт ушёл на страницу ошибки: {d.current_url}")
        errors = d.find_elements(
            By.XPATH,
            "//*[contains(text(), 'непредвиденная ошибка') or contains(text(), 'Непредвиденная ошибка')]",
        )
        visible_errors = [el for el in errors if el.is_displayed()]
        if visible_errors:
            raise RuntimeError("Сайт показал: " + visible_errors[0].text.strip()[:300])
        for el in d.find_elements(*locator):
            href = el.get_attribute("href") or ""
            if el.is_displayed() and href and href not in known_hrefs:
                return el
        return False

    try:
        link = wait.until(ready)
    except TimeoutException:
        hint = f"Новый отчёт {fmt(start)} — {fmt(end)} не появился со ссылкой «Скачать» за {wait._timeout}с"
        dump_debug(driver, "report_not_ready", hint)
        raise RuntimeError(hint) from None
    except RuntimeError as exc:
        dump_debug(driver, "site_error", str(exc))
        raise
    href = link.get_attribute("href")
    logger.info("Шаг 5 ок: новая ссылка «Скачать»: %s", href)
    return link


def chrome_download_dir(final_dir: Path) -> Path:
    """Chrome плохо качает на UNC (\\\\Server\\...), поэтому сначала локальный диск."""
    final_dir.mkdir(parents=True, exist_ok=True)
    raw = str(final_dir)
    if raw.startswith("\\\\") or raw.startswith("//"):
        staging = Path.home() / "AppData" / "Local" / "statistic_mail_downloads"
        staging.mkdir(parents=True, exist_ok=True)
        return staging
    return final_dir


def download_watch_dirs(final_dir: Path) -> list[Path]:
    dirs = [final_dir, chrome_download_dir(final_dir)]
    user_downloads = Path.home() / "Downloads"
    if user_downloads.exists():
        dirs.append(user_downloads)
    unique = []
    seen = set()
    for folder in dirs:
        key = str(folder).lower()
        if key not in seen:
            seen.add(key)
            unique.append(folder)
    return unique


def configure_chrome_download(driver, folder: Path):
    path = str(folder)
    for command, payload in (
        ("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": path}),
        ("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": path, "eventsEnabled": True}),
    ):
        try:
            driver.execute_cdp_cmd(command, payload)
            logger.info("Папка скачивания Chrome (%s): %s", command, path)
            return
        except Exception as exc:
            logger.debug("%s недоступен: %s", command, exc)
    logger.warning("Не удалось задать папку скачивания через CDP, полагаемся на prefs")


def list_folder_files(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    try:
        return [folder / name for name in os.listdir(folder) if (folder / name).is_file()]
    except OSError as exc:
        logger.warning("Не удалось прочитать %s: %s", folder, exc)
        return []


def snapshot_files(folders: list[Path]) -> dict[str, tuple[int, float]]:
    snap = {}
    for folder in folders:
        for path in list_folder_files(folder):
            if path.suffix.lower() in {".crdownload", ".tmp"}:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            snap[str(path).lower()] = (stat.st_size, stat.st_mtime)
    return snap


def wait_for_new_download(folders: list[Path], before: dict[str, tuple[int, float]], timeout: int = 120) -> Path:
    deadline = time.time() + timeout
    started_at = time.time()
    last_log = -10
    while time.time() < deadline:
        elapsed = int(time.time() - started_at)
        ready = []
        pending = []
        for folder in folders:
            for path in list_folder_files(folder):
                suffix = path.suffix.lower()
                if suffix in {".crdownload", ".tmp"}:
                    if str(path).lower() not in before:
                        pending.append(path.name)
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                key = str(path).lower()
                prev = before.get(key)
                if prev is None or prev[0] != stat.st_size or abs(prev[1] - stat.st_mtime) > 0.5:
                    ready.append(path)
        if elapsed - last_log >= 10:
            newest = None
            for folder in folders:
                files = list_folder_files(folder)
                if files:
                    try:
                        newest = max(files, key=lambda p: p.stat().st_mtime)
                    except OSError:
                        pass
            logger.info(
                "Ждём файл скачивания... %sс. Новые готовые: %s; незавершённые: %s; самый свежий в папке: %s",
                elapsed,
                [p.name for p in ready] or "нет",
                pending or "нет",
                f"{newest.name} ({datetime.fromtimestamp(newest.stat().st_mtime):%H:%M:%S})" if newest else "пусто",
            )
            last_log = elapsed
        if ready:
            newest_ready = max(ready, key=lambda p: p.stat().st_mtime)
            logger.info("Нашли скачанный файл: %s", newest_ready)
            return newest_ready
        time.sleep(1)
    raise DownloadTimeout(f"Файл не появился за {timeout}с. Смотрели: {[str(p) for p in folders]}")


def place_download(path: Path, final_dir: Path) -> Path:
    final_dir.mkdir(parents=True, exist_ok=True)
    target = final_dir / path.name
    if path.resolve() != target.resolve():
        shutil.copy2(path, target)
        logger.info("Файл скопирован в %s", target)
        return target
    return path


def period_download_link(driver, start: date, end: date):
    links = driver.find_elements(
        By.XPATH,
        report_meta_xpath(start, end) + "//a[contains(@class,'reports__load')]",
    )
    return next((el for el in links if el.is_displayed() and el.get_attribute("href")), None)


def download_report(driver, link, folder: Path) -> Path:
    href = link.get_attribute("href")
    logger.info("Шаг 6: скачиваем, остаёмся на статистике: %s", href)
    watch = download_watch_dirs(folder)
    logger.info("Ищем скачанный файл в: %s", [str(p) for p in watch])
    before = snapshot_files(watch)
    main_handle = driver.current_window_handle
    driver.execute_script("arguments[0].setAttribute('target', '_blank'); arguments[0].click();", link)
    time.sleep(1)
    ensure_window(driver, main_handle)
    if "exception" in (driver.current_url or ""):
        raise RuntimeError(f"Скачивание ушло на ошибку: {driver.current_url}")
    path = wait_for_new_download(watch, before)
    path = place_download(path, folder)
    logger.info("Скачан файл: %s", path.name)
    return path


def login(driver, wait: WebDriverWait):
    open_stats_page(driver, wait)
    if not driver.find_elements(By.NAME, "startDate"):
        raise RuntimeError("После входа нет полей дат")
    logger.info("Страница статистики загружена, даты в полях: %s — %s", *current_input_dates(driver))


def order_one_period(driver, wait: WebDriverWait, start: date, end: date, folder: Path, attempt: int) -> Path:
    known_hrefs = report_download_hrefs(driver, start, end)
    logger.info("Ссылки «Скачать» до заказа: %s", known_hrefs or "нет")
    if attempt > 1:
        existing = period_download_link(driver, start, end)
        if existing:
            logger.info("Отчёт уже есть в списке, повторно не заказываем, только скачиваем")
            return download_report(driver, existing, folder)

    set_dates(driver, wait, start, end)
    wait_stats_applied(driver, wait, start, end)
    click_create_detailed_report(driver, wait)
    confirm_report_email_popup(driver, wait)
    wait_report_progress_done(driver, wait)
    link = wait_download_link(driver, wait, start, end, known_hrefs)
    return download_report(driver, link, folder)


def process_window(driver, wait: WebDriverWait, start: date, end: date, folder: Path):
    logger.info("===== Период %s =====", period_id(start, end))
    if already_received_today(start, end):
        logger.info("За сегодня этот период уже есть в %s, пропускаем", RECEIVED_LOG.name)
        return

    for attempt in range(1, MAX_PERIOD_ATTEMPTS + 1):
        logger.info("Попытка %s/%s для %s", attempt, MAX_PERIOD_ATTEMPTS, period_id(start, end))
        try:
            path = order_one_period(driver, wait, start, end, folder, attempt)
            mark_received(start, end, path)
            return
        except DownloadTimeout as exc:
            logger.warning("%s — не заказываем заново, пробуем ещё раз скачать", exc)
            ensure_window(driver)
        except ReportProgressTimeout as exc:
            logger.warning("%s — отменяем и заказываем заново", exc)
            dump_debug(driver, "progress_retry", str(exc))
            try:
                cancel_in_process_report(driver)
            except Exception:
                logger.exception("Не удалось нажать «Отменить»")
            open_stats_page(driver, wait)
        except Exception:
            logger.exception("Ошибка заказа, переоткрываем страницу и пробуем снова")
            dump_debug(driver, "order_retry", traceback.format_exc())
            try:
                cancel_in_process_report(driver)
            except Exception:
                logger.debug("Отмена недоступна")
            open_stats_page(driver, wait)

    raise RuntimeError(f"Не удалось получить отчёт {period_id(start, end)} за {MAX_PERIOD_ATTEMPTS} попыток")


def build_driver() -> webdriver.Chrome:
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    chrome_dir = chrome_download_dir(DOWNLOAD_DIR)
    if chrome_dir != DOWNLOAD_DIR:
        logger.info("Проект на сетевом диске, Chrome качает в %s", chrome_dir)
    chrome_options = webdriver.ChromeOptions()
    chrome_options.binary_location = CHROME_PATH
    chrome_options.add_experimental_option(
        "prefs",
        {
            "download.default_directory": str(chrome_dir),
            "download.prompt_for_download": False,
            "download.directory_upgrade": True,
            "safebrowsing.enabled": True,
        },
    )
    service = Service(executable_path=DRIVER_PATH, log_path=DRIVER_LOG_PATH)
    driver = webdriver.Chrome(service=service, options=chrome_options)
    configure_chrome_download(driver, chrome_dir)
    return driver


def mapped_dir(path: Path) -> Path:
    """CMD не умеет UNC как текущую папку — подставляем букву диска, если она смонтирована."""
    path = path.resolve()
    if not str(path).startswith("\\\\"):
        return path
    for letter in "ZYXWVUTSRQPONMLKJIHGFEDCBA":
        root = Path(f"{letter}:/")
        if not root.exists():
            continue
        for depth in (2, 3, 1):
            if len(path.parts) < depth:
                continue
            mapped = root / Path(*path.parts[-depth:])
            if (mapped / "postal_run.bat").exists():
                logger.info("UNC %s -> диск %s", path, mapped)
                return mapped
    return path


def postal_run_env() -> dict:
    """Не передаём venv statistic_mail — иначе postal_run.bat берёт чужой python без psycopg."""
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    venv_hint = str((BASE_DIR / ".venv").resolve()).lower()
    path_parts = [
        part
        for part in env.get("PATH", "").split(os.pathsep)
        if part and venv_hint not in part.lower()
    ]
    env["PATH"] = os.pathsep.join(path_parts)
    return env


def find_postal_python(parent: Path, env: dict) -> list[str] | None:
    """Python с pandas/psycopg: локальный .venv, затем py -3, затем python из PATH."""
    for candidate in (
        parent / ".venv" / "Scripts" / "python.exe",
        parent / "venv" / "Scripts" / "python.exe",
    ):
        if candidate.exists():
            return [str(candidate)]
    probes = (
        ["py", "-3"],
        ["python"],
        ["python3"],
    )
    for cmd in probes:
        try:
            check = subprocess.run(
                cmd + ["-c", "import pandas, psycopg, openpyxl, dotenv"],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if check.returncode == 0:
            return cmd
    return None


def start_postal_run():
    """Запускает process_postal.py / postal_run.bat рядом с папкой statistic_mail."""
    parent = mapped_dir(BASE_DIR.parent)
    py_script = parent / "process_postal.py"
    bat = parent / "postal_run.bat"
    env = postal_run_env()
    parent_s = str(parent)

    if py_script.exists():
        python_cmd = find_postal_python(parent, env)
        if not python_cmd:
            logger.error(
                "Не найден Python с pandas/psycopg/openpyxl/dotenv (venv statistic_mail не подходит). "
                "Создайте %s\\.venv и установите пакеты, либо добавьте системный Python в PATH.",
                parent,
            )
            return
        logger.info("Загружаем почтовые реестры: %s %s", " ".join(python_cmd), py_script)
        completed = subprocess.run(
            python_cmd + [str(py_script)],
            cwd=parent_s,
            env=env,
            capture_output=True,
            text=True,
        )
        if completed.stdout:
            for line in completed.stdout.strip().splitlines():
                logger.info("postal | %s", line)
        if completed.stderr:
            for line in completed.stderr.strip().splitlines():
                logger.error("postal | %s", line)
        if completed.returncode:
            logger.error("process_postal.py завершился с кодом %s", completed.returncode)
        else:
            logger.info("process_postal.py завершился успешно")
        return

    if os.name != "nt":
        sh = parent / "postal_run.sh"
        if sh.exists():
            logger.info("Запускаем следующий скрипт: %s", sh)
            completed = subprocess.run(["bash", str(sh)], cwd=parent_s, env=env)
            if completed.returncode:
                logger.error("postal_run завершился с кодом %s", completed.returncode)
            else:
                logger.info("postal_run завершился успешно")
            return
    if not bat.exists():
        logger.warning("Рядом с %s нет process_postal.py / postal_run.bat", parent)
        return
    logger.info("Запускаем следующий скрипт: %s (папка %s)", bat, parent)
    completed = subprocess.run(
        ["cmd", "/c", f'call "{bat}" nopause'],
        cwd=parent_s,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
    )
    if completed.stdout:
        for line in completed.stdout.strip().splitlines():
            logger.info("postal | %s", line)
    if completed.stderr:
        for line in completed.stderr.strip().splitlines():
            logger.error("postal | %s", line)
    if completed.returncode:
        logger.error("postal_run завершился с кодом %s", completed.returncode)
    else:
        logger.info("postal_run завершился успешно")


def main():
    if not EMAIL or not PASSWORD:
        raise SystemExit("Заполните EMAIL и PASSWORD в .env")

    setup_logging()
    windows = report_windows(date.today(), REPORT_MONTHS, MONTHS_PER_REPORT)
    logger.info("Нужны 3 отчёта за %s:", date.today().isoformat())
    for start, end in windows:
        status = "уже есть" if already_received_today(start, end) else "заказать"
        logger.info("  %s [%s]", period_id(start, end), status)

    driver = build_driver()
    wait = WebDriverWait(driver, 30)
    finished_ok = False
    try:
        login(driver, wait)
        for start, end in windows:
            process_window(driver, wait, start, end, DOWNLOAD_DIR)
        logger.info("Все отчёты за сегодня обработаны. Журнал: %s", RECEIVED_LOG)
        finished_ok = True
    except KeyboardInterrupt:
        logger.warning("Остановлено пользователем")
    except Exception:
        logger.exception("Скрипт остановился с ошибкой")
        dump_debug(driver, "fatal", traceback.format_exc())
        raise
    finally:
        try:
            driver.quit()
        except KeyboardInterrupt:
            logger.debug("Закрытие браузера прервано")
        except Exception:
            logger.debug("Браузер уже закрыт")
        logger.info("Браузер закрыт")
    if finished_ok:
        start_postal_run()


if __name__ == "__main__":
    main()
