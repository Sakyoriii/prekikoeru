"""Web UI 第二轮：需关注/中断/排队/运行中任务的可操作性与失败原因展示。"""

from __future__ import annotations

import shutil
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
WEB = Path(r"H:\dsh_workspace\web\dist\index.html")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.app.task_manager import TaskEvent  # noqa: E402
from prekikoeru.core.tasks import Stage, TaskError, TaskStatus  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

from selenium import webdriver  # noqa: E402
from selenium.webdriver.chrome.options import Options  # noqa: E402
from selenium.webdriver.chrome.service import Service  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.support import expected_conditions as EC  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\ui2")
PORT = 8813
TOKEN = "uitest2"
RESULTS = []

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def check(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""))


def snapshot():
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/api/snapshot", headers={"X-PK-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=5) as resp:
        import json
        return json.loads(resp.read().decode("utf-8"))


def row_by_rj(driver, rj):
    for row in driver.find_elements(By.CSS_SELECTOR, ".row"):
        if rj in row.text:
            return row
    return None


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    service = EngineService(runtime).attach()
    manager = runtime.manager
    now = datetime.now()

    def submit(name):
        path = BASE / name
        path.write_bytes(b"x")
        return manager.submit(path)

    att = submit("RJ01000011_rename_failed.zip")
    att.status = TaskStatus.NEEDS_ATTENTION
    att.stage = Stage.RENAME
    att.progress = 0.99
    att.error = TaskError(code="PK-2001", message="元数据抓取失败，已保留原名", stage=Stage.RENAME)
    att.started_at = now
    att.finished_at = now
    manager.store.upsert_task(att)
    service.handle_event(TaskEvent(kind="needs_attention", task=att))

    intr = submit("RJ01000012_interrupted.zip")
    intr.status = TaskStatus.INTERRUPTED
    intr.progress = 0.4
    intr.error = TaskError(code="PK-0003", message="上次退出时任务尚未完成")
    manager.store.upsert_task(intr)
    service.handle_event(TaskEvent(kind="interrupted", task=intr))

    submit("RJ01000013_queued.zip")

    run_task = submit("RJ01000014_running.zip")
    run_task.status = TaskStatus.EXTRACTING
    run_task.progress = 0.5
    run_task.current_file = "track.wav"
    run_task.started_at = now
    manager.store.upsert_task(run_task)
    service.handle_event(TaskEvent(kind="progress", task=run_task))

    server = EngineServer(service, token=TOKEN, port=PORT, ui_path=WEB).start()
    import os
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
    options.add_argument("--user-data-dir=H:\\dsh_workspace\\prekikoeru-next-v2\\tests\\manual\\chromeprof2")
    options.add_argument("--window-size=1280,860")
    driver = webdriver.Chrome(
        service=Service(r"H:\dsh_workspace\tools_cd\chromedriver-win64\chromedriver.exe"),
        options=options,
    )
    driver.set_window_size(1280, 860)
    try:
        driver.get(f"{server.base_url}/?t={TOKEN}")
        WebDriverWait(driver, 10).until(lambda d: len(d.find_elements(By.CSS_SELECTOR, ".row")) == 4)
        time.sleep(0.6)

        # 运行中任务：UI 是否提供取消
        running_row = row_by_rj(driver, "RJ01000014")
        check("找到运行中行", running_row is not None)
        running_row.click()
        time.sleep(0.4)
        drawer_text = driver.find_element(By.CSS_SELECTOR, ".drawer").text
        cancel_visible = any(word in drawer_text for word in ("取消", "中止", "停止"))
        check("运行中任务在抽屉里可取消", cancel_visible, f"drawer={drawer_text[:120]!r}")
        driver.find_element(By.CSS_SELECTOR, ".dr-close").click()
        time.sleep(0.3)

        # 需关注任务：查看原因是否展示错误，主按钮是否有效
        att_row = row_by_rj(driver, "RJ01000011")
        check("找到需关注行", att_row is not None)
        att_row.find_element(By.XPATH, ".//button[contains(., '查看原因')]").click()
        time.sleep(0.5)
        drawer = driver.find_element(By.CSS_SELECTOR, ".drawer")
        drawer_text = drawer.text
        check(
            "需关注抽屉显示失败原因",
            "元数据抓取失败" in drawer_text,
            f"drawer={drawer_text[:160]!r}",
        )
        primary = drawer.find_element(By.CSS_SELECTOR, ".dr-foot button.primary")
        before = snapshot()["tasks"]
        primary.click()
        time.sleep(0.5)
        after = snapshot()["tasks"]
        state_before = next(t["state"] for t in before if t["id"] == att.id)
        state_after = next(t["state"] for t in after if t["id"] == att.id)
        check(
            "需关注任务可以被重试（主按钮不是空操作）",
            state_after != state_before or state_after in {"queued", "probing"},
            f"{state_before} -> {state_after}, primary={primary.text!r}",
        )
        if driver.find_elements(By.CSS_SELECTOR, ".dr-close"):
            driver.find_element(By.CSS_SELECTOR, ".dr-close").click()
            time.sleep(0.3)

        # 中断任务：能否删除/恢复
        intr_row = row_by_rj(driver, "RJ01000012")
        check("找到中断行", intr_row is not None)
        intr_row.click()
        time.sleep(0.4)
        drawer = driver.find_element(By.CSS_SELECTOR, ".drawer")
        intr_text = drawer.text
        check(
            "中断任务抽屉给出恢复/丢弃入口",
            any(word in intr_text for word in ("恢复", "重试", "丢弃")),
            f"drawer={intr_text[:160]!r}",
        )
        drawer.find_element(By.XPATH, ".//button[contains(., '删除')]").click()
        time.sleep(0.8)
        still = row_by_rj(driver, "RJ01000012")
        check("中断任务可以从列表删除", still is None, f"row_still_there={still is not None}")

        # 排队任务：跳过/取消入口
        queued_row = row_by_rj(driver, "RJ01000013")
        if queued_row is not None:
            queued_row.click()
            time.sleep(0.4)
            drawer_text = driver.find_element(By.CSS_SELECTOR, ".drawer").text
            check(
                "排队任务可跳过/取消",
                "跳过" in drawer_text or "取消" in drawer_text,
                f"drawer={drawer_text[:120]!r}",
            )

        driver.save_screenshot(str(BASE / "ui2.png"))
    finally:
        driver.quit()
        server.stop()
        runtime.close()

    failed = [item for item in RESULTS if not item[1]]
    print("\n==== SUMMARY ====")
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    for name, ok, detail in failed:
        print("FAILED:", name, "|", detail)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
