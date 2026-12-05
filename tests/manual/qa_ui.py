"""Web UI 黑盒测试：真引擎 + 真 Chrome，验证接线和错误反馈。

只读取/驱动 web/dist 的构建产物，不改项目源码。
"""

from __future__ import annotations

import json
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
from prekikoeru.core.tasks import TaskError, TaskStatus  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

from selenium import webdriver  # noqa: E402
from selenium.webdriver.chrome.options import Options  # noqa: E402
from selenium.webdriver.chrome.service import Service  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.support import expected_conditions as EC  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\ui")
PORT = 8812
TOKEN = "uitest-token"
RESULTS = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""))


def api(path: str):
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}{path}", headers={"X-PK-Token": TOKEN}
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def seed(service, manager, root: Path):
    """造 5 条状态各异的任务；不启动 worker，因此不会真的解压。"""
    now = datetime.now()

    def submit(name: str):
        path = root / name
        path.write_bytes(b"x")
        return manager.submit(path)

    done = submit("RJ01000001_done.zip")
    done.status = TaskStatus.DONE
    done.progress = 1.0
    done.started_at = now
    done.finished_at = now
    manager.store.upsert_task(done)
    service.handle_event(TaskEvent(kind="done", task=done))

    failed = submit("RJ01000002_failed.zip")
    failed.status = TaskStatus.FAILED
    failed.stage = None
    failed.progress = 0.4
    failed.error = TaskError(code="PK-1001", message="7z 启动失败", stage=None)
    failed.started_at = now
    failed.finished_at = now
    manager.store.upsert_task(failed)
    service.handle_event(TaskEvent(kind="failed", task=failed))

    pw = submit("RJ01000003_locked.zip")
    pw.status = TaskStatus.NEEDS_PASSWORD
    pw.progress = 0.03
    pw.error = TaskError(code="PK-1102", message="没有匹配的密码", stage=None)
    manager.store.upsert_task(pw)
    service.handle_event(TaskEvent(kind="needs_password", task=pw))

    running = submit("RJ01000004_running.zip")
    running.status = TaskStatus.EXTRACTING
    running.progress = 0.4
    running.current_file = "disc1/track.wav"
    running.started_at = now
    manager.store.upsert_task(running)
    service.handle_event(TaskEvent(kind="progress", task=running))

    submit("RJ01000005_queued.zip")  # 保持 queued
    return [done, failed, pw, running]


def wait_rows(driver, count, timeout=10):
    WebDriverWait(driver, timeout).until(
        lambda d: len(d.find_elements(By.CSS_SELECTOR, ".row")) >= count
    )


def body_text(driver) -> str:
    return driver.find_element(By.TAG_NAME, "body").text


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.pipeline.output_root = Path(runtime.config.paths.output)
    service = EngineService(runtime).attach()
    manager = runtime.manager
    assert manager is not None
    seed(service, manager, BASE)

    server = EngineServer(service, token=TOKEN, port=PORT, ui_path=WEB).start()
    print("engine:", server.base_url)

    options = Options()
    import os
    chtmp = BASE / "chtmp"
    chtmp.mkdir(parents=True, exist_ok=True)
    os.environ["TEMP"] = str(chtmp)
    os.environ["TMP"] = str(chtmp)
    options.add_argument("--disable-extensions")
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-gpu")
    options.add_argument("--no-first-run")
    options.add_argument("--user-data-dir=H:\\dsh_workspace\\prekikoeru-next-v2\\tests\\manual\\chromeprof")
    options.add_argument("--window-size=1280,860")
    driver = webdriver.Chrome(
        service=Service(r"H:\dsh_workspace\tools_cd\chromedriver-win64\chromedriver.exe"),
        options=options,
    )
    driver.set_window_size(1280, 860)
    try:
        driver.get(f"{server.base_url}/?t={TOKEN}")
        wait_rows(driver, 5)
        time.sleep(1.0)
        text = body_text(driver)
        check("页面进入 live 模式（不是演示数据）", "演示模式" not in text, text[:120].replace("\n", " | "))
        check("5 条顶层任务全部渲染", len(driver.find_elements(By.CSS_SELECTOR, ".row")) == 5)

        # 1) 运行中顶栏按钮文案
        run_btn = driver.find_element(By.CSS_SELECTOR, "header.topbar button.btn.primary")
        check(
            "运行中顶栏按钮是「暂停」",
            api("/api/snapshot")["session"]["state"] == "running" and run_btn.text.strip() == "暂停",
            f"session={api('/api/snapshot')['session']['state']}, label={run_btn.text.strip()!r}",
        )

        # 2) 临时密码弹窗是否把演示密码灌进 live 模式
        driver.find_element(By.CSS_SELECTOR, ".pw-half.tmp").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, "textarea.lines")))
        area = driver.find_element(By.CSS_SELECTOR, "textarea.lines")
        check(
            "live 模式临时密码框不预填演示密码",
            area.get_attribute("value").strip() == "",
            f"value={area.get_attribute('value')!r}, engine_temp={api('/api/passwords')['temp']}",
        )
        driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
        time.sleep(0.3)

        # 3) 补密码弹窗：硬编码密码库条数
        pw_row = None
        for row in driver.find_elements(By.CSS_SELECTOR, ".row"):
            if "补密码" in row.text:
                pw_row = row
                break
        check("找到待密码行", pw_row is not None)
        if pw_row is not None:
            pw_row.find_element(By.CSS_SELECTOR, "button.accent").click()
            WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".pkg")))
            modal_text = driver.find_element(By.CSS_SELECTOR, ".modal-main").text
            lib_count = len(api("/api/passwords")["library"])
            check(
                "补密码弹窗不再写死密码库条数",
                "当前 12 条" not in modal_text and "密码库" in modal_text,
                f"actual={lib_count}, modal={modal_text.splitlines()[0:3]}",
            )

            # 4) 复选框必须控制“存入密码库”按钮
            checkbox = driver.find_element(By.CSS_SELECTOR, ".modal-main input[type=checkbox]")
            check("复选框默认未勾选", not checkbox.is_selected())
            driver.find_element(By.CSS_SELECTOR, ".modal-main input[type=text]").send_keys("test-pw")
            before = len(api("/api/passwords")["library"])
            save_button = driver.find_element(By.XPATH, "//button[contains(., '存入密码库并重试')]")
            check("未勾选时存入按钮禁用", not save_button.is_enabled())
            checkbox.click()
            check("勾选后存入按钮可用", save_button.is_enabled())
            save_button.click()
            time.sleep(1.0)
            after = len(api("/api/passwords")["library"])
            check(
                "勾选固定密码后「存入密码库」会入库",
                after > before,
                f"library {before} -> {after}",
            )
            if driver.find_elements(By.CSS_SELECTOR, ".modal-main"):
                driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
                time.sleep(0.3)

        # 5) 设置保存失败时是否可见
        driver.find_element(By.CSS_SELECTOR, "button.icon-btn[title='设置']").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".mnav")))
        driver.find_element(By.XPATH, "//nav[contains(@class,'mnav')]/button[contains(., '解压')]").click()
        time.sleep(0.2)
        parallel = driver.find_element(By.CSS_SELECTOR, "input[type=number]")
        parallel.clear()
        parallel.send_keys("0")
        before_parallel = api("/api/snapshot")["settings"]["parallel"]
        driver.find_element(By.XPATH, "//button[contains(., '保存')]").click()
        time.sleep(1.0)
        modal_open = bool(driver.find_elements(By.CSS_SELECTOR, ".modal-main"))
        after_parallel = api("/api/snapshot")["settings"]["parallel"]
        text_after = body_text(driver)
        error_visible = any(
            word in text_after for word in ("parallel", "1–32", "1-32", "需要在")
        )
        check(
            "设置保存失败（parallel=0）时有可见错误提示",
            error_visible,
            f"modal_open={modal_open}, parallel {before_parallel}->{after_parallel}, error_visible={error_visible}",
        )

        # 6) 恢复默认是否把个人绝对路径写进 live 设置
        if not driver.find_elements(By.CSS_SELECTOR, ".modal-main"):
            driver.find_element(By.CSS_SELECTOR, "button.icon-btn[title='设置']").click()
            WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".mnav")))
        driver.find_element(By.XPATH, "//nav[contains(@class,'mnav')]/button[contains(., '基本')]").click()
        time.sleep(0.2)
        out_input = driver.find_element(By.CSS_SELECTOR, ".mbody input[type=text]")
        real_before = out_input.get_attribute("value")
        driver.find_element(By.XPATH, "//button[contains(., '恢复默认')]").click()
        WebDriverWait(driver, 5).until(EC.alert_is_present()).accept()
        time.sleep(0.3)
        after_default = driver.find_element(By.CSS_SELECTOR, ".mbody input[type=text]").get_attribute("value")
        check(
            "「恢复默认」不使用写死的个人路径",
            "音声" not in (after_default or ""),
            f"before={real_before!r}, after_default={after_default!r}",
        )
        driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
        time.sleep(0.3)

        # 7) 清空列表（确认两次）
        clear_btn = driver.find_element(By.CSS_SELECTOR, "button.chip.clear")
        if clear_btn.is_enabled():
            clear_btn.click()
            time.sleep(0.2)
            clear_btn.click()
            time.sleep(1.0)
        rows_after_clear = driver.find_elements(By.CSS_SELECTOR, ".row")
        titles_after_clear = " | ".join(row.text.split("\n")[0] for row in rows_after_clear)
        check(
            "清空列表只移除已结束任务（done/failed），保留排队/运行中",
            len(rows_after_clear) == 3
            and "RJ01000001" not in titles_after_clear
            and "RJ01000002" not in titles_after_clear,
            f"rows={len(rows_after_clear)}, titles={titles_after_clear}",
        )

        # 8) 全部结束后（idle）顶栏按钮文案
        running_tasks = [t for t in service.snapshot()["tasks"] if t["state"] == "extracting"]
        if running_tasks:
            for dto in running_tasks:
                task = service._tasks[dto["id"]]
                task.status = TaskStatus.DONE
                task.progress = 1.0
                task.finished_at = datetime.now()
                manager.store.upsert_task(task)
                service.handle_event(TaskEvent(kind="done", task=task))
            time.sleep(0.8)
        idle_state = api("/api/snapshot")["session"]["state"]
        run_btn = driver.find_element(By.CSS_SELECTOR, "header.topbar button.btn.primary")
        check(
            "空闲时顶栏按钮是「开始」",
            idle_state == "idle" and run_btn.text.strip() == "开始",
            f"session={idle_state}, label={run_btn.text.strip()!r}",
        )

        driver.save_screenshot(str(BASE / "ui.png"))
        print("console:", [entry for entry in driver.get_log("browser") if entry["level"] in ("SEVERE", "WARNING")][:5])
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
