"""P1 UI 验证：速度、批次摘要、诊断、密码库编辑、临时密码覆盖。"""

from __future__ import annotations

import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
WEB = Path(r"H:\dsh_workspace\web\dist\index.html")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.app.task_manager import TaskEvent  # noqa: E402
from prekikoeru.core.tasks import Task, TaskStatus  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

from selenium import webdriver  # noqa: E402
from selenium.webdriver.chrome.options import Options  # noqa: E402
from selenium.webdriver.chrome.service import Service  # noqa: E402
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys  # noqa: E402
from selenium.webdriver.support import expected_conditions as EC  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\p1ui")
PORT = 8816
TOKEN = "uip1"
RESULTS = []
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""))


def api(path):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers={"X-PK-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=10) as resp:
        import json
        return json.loads(resp.read().decode("utf-8"))


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    runtime = Runtime.create(root=BASE / "data", need_sevenzip=True, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    service = EngineService(runtime).attach()

    archive = BASE / "RJ01000051_speed.zip"
    archive.write_bytes(b"x")
    task = Task(source=archive, name=archive.name, status=TaskStatus.EXTRACTING)
    task.progress = 0.4
    task.current_file = "disc/track.wav"
    task.speed_bps = 123 * 1024 * 1024
    service._tasks[task.id] = task
    service.handle_event(TaskEvent(kind="progress", task=task))

    # 密码库/临时密码准备
    service.add_password("pw-one", note="备注一")
    service.add_password("pw-two")
    service.apply_temp_passwords(["temp-a", "temp-b"])

    server = EngineServer(service, token=TOKEN, port=PORT, ui_path=WEB).start()
    chtmp = BASE / "chtmp"
    chtmp.mkdir(parents=True, exist_ok=True)
    import os
    os.environ["TEMP"] = str(chtmp)
    os.environ["TMP"] = str(chtmp)
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    options.add_argument("--no-first-run")
    options.add_argument("--user-data-dir=H:\\dsh_workspace\\prekikoeru-next-v2\\tests\\manual\\chromeprof-p1")
    driver = webdriver.Chrome(
        service=Service(r"H:\dsh_workspace\tools_cd\chromedriver-win64\chromedriver.exe"),
        options=options,
    )
    driver.set_window_size(1360, 900)
    try:
        driver.get(f"{server.base_url}/?t={TOKEN}")
        WebDriverWait(driver, 10).until(lambda d: len(d.find_elements(By.CSS_SELECTOR, ".row")) >= 1)
        time.sleep(1.0)

        body = driver.find_element(By.TAG_NAME, "body").text
        check("行内显示真实写盘速度", "123 MB/s" in body, f"body_has={('123 MB/s' in body)}")

        # 批次摘要事件
        service.handle_event(TaskEvent(kind="batch_done", task=task))
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".batchbar")))
        check("批次完成摘要可见", "本批完成" in driver.find_element(By.CSS_SELECTOR, ".batchbar").text)
        driver.find_element(By.CSS_SELECTOR, ".batchbar button").click()

        # 诊断
        driver.find_element(By.XPATH, "//button[contains(., '诊断')]").click()
        WebDriverWait(driver, 20).until(
            lambda d: "最近日志" in d.find_element(By.CSS_SELECTOR, "pre.diag").text
        )
        diag = driver.find_element(By.CSS_SELECTOR, "pre.diag").text
        check("诊断显示环境与日志", "数据目录" in diag and "batch done" in diag, diag[:80])
        driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
        time.sleep(0.3)

        # 密码库编辑：两条 prompt 输入新密码/备注
        driver.find_element(By.CSS_SELECTOR, ".pw-half.db").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".ptable")))
        table = driver.find_element(By.CSS_SELECTOR, ".ptable").text
        check("密码库显示备注", "备注一" in table)
        driver.find_element(By.XPATH, "//button[contains(., '编辑')]").click()
        alert = WebDriverWait(driver, 5).until(EC.alert_is_present())
        alert.send_keys("-edited")
        alert.accept()
        alert = WebDriverWait(driver, 5).until(EC.alert_is_present())
        alert.send_keys("已编辑")
        alert.accept()
        time.sleep(1.0)
        library = api("/api/passwords")["library"]
        check(
            "密码库编辑生效",
            any(item["secret"] == "-edited" and item["note"] == "已编辑" for item in library),
            str([(i["secret"], i["note"]) for i in library]),
        )
        import_file = BASE / "import-passwords.json"
        import_file.write_text(
            '{"entries":[{"secret":"imported-pw","note":"导入"}]}',
            encoding="utf-8",
        )
        driver.find_element(By.CSS_SELECTOR, ".modal input[type=file]").send_keys(str(import_file))
        time.sleep(1.0)
        imported = api("/api/passwords")["library"]
        check(
            "密码库导入生效",
            any(item["secret"] == "imported-pw" for item in imported),
            str([(i["secret"], i["note"]) for i in imported]),
        )
        driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
        time.sleep(0.3)

        # 临时密码打开时加载现有 temp，应用时覆盖
        driver.find_element(By.CSS_SELECTOR, ".pw-half.tmp").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, "textarea.lines")))
        area = driver.find_element(By.CSS_SELECTOR, "textarea.lines")
        check("临时密码加载现有 temp", area.get_attribute("value") == "temp-a\ntemp-b", repr(area.get_attribute("value")))
        area.clear()
        area.send_keys("temp-b\ntemp-c")
        driver.find_element(By.XPATH, "//button[contains(., '应用')]").click()
        time.sleep(1.0)
        check("临时密码应用为覆盖", api("/api/passwords")["temp"] == ["temp-b", "temp-c"], str(api("/api/passwords")["temp"]))
        driver.save_screenshot(str(BASE / "p1ui.png"))
    finally:
        driver.quit()
        server.stop()
        runtime.close()

    failed = [name for name, ok in RESULTS if not ok]
    print("\n==== SUMMARY ====")
    print(f"{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    for name in failed:
        print("FAILED:", name)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
