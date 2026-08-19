"""Единая установка расписания: Windows — schtasks, Linux/macOS — crontab."""

from __future__ import annotations

import platform
import re
import subprocess
import sys
from pathlib import Path

from bootstrap import ROOT, project_python

SCHEDULE = ROOT / "schedule.txt"
TASK_PREFIX = "StatisticMail"
CRON_MARK = "# StatisticMail"


def read_times() -> list[str]:
    if not SCHEDULE.exists():
        raise SystemExit(f"Нет файла {SCHEDULE}")
    times = []
    for raw in SCHEDULE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not re.fullmatch(r"\d{1,2}:\d{2}", line):
            raise SystemExit(f"Некорректное время в schedule.txt: {line!r}. Нужен формат HH:MM")
        hours, minutes = line.split(":")
        times.append(f"{int(hours):02d}:{minutes}")
    if not times:
        raise SystemExit("В schedule.txt нет ни одного времени запуска")
    return times


def run_cmd(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(args, check=check, text=True, capture_output=True)


def runner_command() -> str:
    python = project_python()
    script = ROOT / "run.py"
    return f'"{python}" "{script}"'


def ps_quote(value: str) -> str:
    return value.replace("'", "''")


def install_windows_task(name: str, time_str: str):
    python = ps_quote(str(project_python()))
    script = ps_quote(str(ROOT / "run.py"))
    task_name = ps_quote(name)
    command = (
        "$action = New-ScheduledTaskAction "
        f"-Execute '{python}' -Argument '\"{script}\"'; "
        f"$trigger = New-ScheduledTaskTrigger -Daily -At '{time_str}'; "
        "$settings = New-ScheduledTaskSettingsSet -WakeToRun -StartWhenAvailable; "
        "Register-ScheduledTask "
        f"-TaskName '{task_name}' "
        "-Action $action "
        "-Trigger $trigger "
        "-Settings $settings "
        "-Force | Out-Null"
    )
    run_cmd(["powershell", "-NoProfile", "-Command", command])


def install_windows(times: list[str]):
    command = runner_command()
    for time_str in times:
        name = f"{TASK_PREFIX}_{time_str.replace(':', '')}"
        print(f"Windows: создаю задание {name} на {time_str} с пробуждением компьютера")
        print(f"  {command}")
        install_windows_task(name, time_str)
    print(f"Готово: {len(times)} заданий. Снять: python install_schedule.py --uninstall")


def uninstall_windows(times: list[str]):
    for time_str in times:
        name = f"{TASK_PREFIX}_{time_str.replace(':', '')}"
        print(f"Windows: удаляю {name}")
        run_cmd(["schtasks", "/Delete", "/TN", name, "/F"], check=False)


def current_crontab() -> list[str]:
    result = subprocess.run(["crontab", "-l"], text=True, capture_output=True)
    if result.returncode != 0:
        return []
    return result.stdout.splitlines()


def set_crontab(lines: list[str]):
    text = "\n".join(lines).rstrip() + "\n"
    subprocess.run(["crontab", "-"], input=text, text=True, check=True)


def install_cron(times: list[str]):
    command = runner_command()
    kept = [line for line in current_crontab() if CRON_MARK not in line]
    for time_str in times:
        hour, minute = time_str.split(":")
        kept.append(f"{int(minute)} {int(hour)} * * * {command} {CRON_MARK}")
        print(f"cron: {time_str} -> {command}")
    set_crontab(kept)
    print("Готово. Снять: python3 install_schedule.py --uninstall")


def uninstall_cron():
    kept = [line for line in current_crontab() if CRON_MARK not in line]
    set_crontab(kept)
    print("Строки StatisticMail убраны из crontab")


def main():
    uninstall = "--uninstall" in sys.argv
    system = platform.system()
    print(f"Система: {system} ({platform.platform()})")
    times = read_times()
    if system == "Windows":
        uninstall_windows(times) if uninstall else install_windows(times)
        return
    if system in {"Linux", "Darwin"}:
        uninstall_cron() if uninstall else install_cron(times)
        return
    raise SystemExit(f"Неизвестная ОС: {system}")


if __name__ == "__main__":
    main()
