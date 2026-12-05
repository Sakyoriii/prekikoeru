"""抽屉打开时，运行中任务的每条进度是否都会重新拉一次 detail（并清空内容）。"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
WEB = Path(r"H:\dsh_workspace\web\dist\index.html")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.app.task_manager import TaskEvent  # noqa: E402
from prekikoeru.core.models import ArchiveEntry, ArchiveInfo  # noqa: E402
from prekikoeru.core.tasks import TaskStatus  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

from selenium import webdriver  # noqa: E402
from selenium.webdriver.chrome.options import Options  # noqa: E402
from selenium.webdriver.chrome.service import Service  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\drawer")
PORT = 8815
TOKEN = "uidrawer"
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    runtime = Runtime.create(root=BASE / "data", need_sevenzip=False, detect_interrupted=False)
    service = EngineService(runtime).attach()
    archive = BASE / "RJ01000031_running.zip"
    archive.write_bytes(b"x")
    task = __import__("prekikoeru.core.tasks", fromlist=["Task"]).Task(source=archive)
    task.status = TaskStatus.EXTRACTING
    task.progress = 0.3
    task.current_file = "track.wav"
    task.archive = ArchiveInfo(
        format="7z",
        entries=[ArchiveEntry(path=f"disc/track{i}.wav", size=1000) for i in range(50)],
        total_size=50_000,
    )
    service._tasks[task.id] = task
    service.handle_event(TaskEvent(kind="progress", task=task))

    calls = []
    orig = service.detail

    def counted(tid):
        calls.append(time.monotonic())
        return orig(tid)

    service.detail = counted  # type: ignore[assignment]
    server = EngineServer(service, token=TOKEN, port=PORT, ui_path=WEB).start()

    chtmp = BASE / "chtmp"
    chtmp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(chtmp)
    os.environ["TMP"] = str(chtmp)
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    options.add_argument("--no-first-run")
    options.add_argument("--user-data-dir=H:\\dsh_workspace\\prekikoeru-next-v2\\tests\\manual\\chromeprof4")
    driver = webdriver.Chrome(
        service=Service(r"H:\dsh_workspace\tools_cd\chromedriver-win64\chromedriver.exe"),
        options=options,
    )
    driver.set_window_size(1280, 860)
    try:
        driver.get(f"{server.base_url}/?t={TOKEN}")
        WebDriverWait(driver, 10).until(lambda d: len(d.find_elements(By.CSS_SELECTOR, ".row")) >= 1)
        time.sleep(0.8)
        driver.find_element(By.CSS_SELECTOR, ".row").click()
        WebDriverWait(driver, 5).until(lambda d: "包内结构" in d.find_element(By.CSS_SELECTOR, ".drawer").text)
        print("initial calls:", len(calls))
        calls.clear()

        # 2 秒里每 100ms 推一次进度
        for i in range(20):
            task.progress = min(0.99, task.progress + 0.01)
            service.handle_event(TaskEvent(kind="progress", task=task))
            time.sleep(0.1)
        time.sleep(0.5)
        print("detail calls during 2s progress:", len(calls))
        print("drawer still shows archive:", "包内结构" in driver.find_element(By.CSS_SELECTOR, ".drawer").text)
        driver.save_screenshot(str(BASE / "drawer.png"))
    finally:
        driver.quit()
        server.stop()
        runtime.close()


if __name__ == "__main__":
    main()
