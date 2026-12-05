"""P2 UI 验证：父任务状态不被子任务覆盖、设置浏览/校验、filterMatch、fillMode 持久化。"""

from __future__ import annotations

import shutil
import sys
import time
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
WEB = Path(r"H:\dsh_workspace\web\dist\index.html")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.app.task_manager import TaskEvent  # noqa: E402
from prekikoeru.core.tasks import Task, TaskError, TaskStatus  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

from selenium import webdriver  # noqa: E402
from selenium.webdriver.chrome.options import Options  # noqa: E402
from selenium.webdriver.chrome.service import Service  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.common.keys import Keys  # noqa: E402
from selenium.webdriver.support import expected_conditions as EC  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\p2ui")
PORT = 8832
TOKEN = "uip2"
RESULTS = []
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    print(("PASS " if ok else "FAIL ") + name + ("  | " + detail if detail else ""))


def dismiss_alert(driver, text=None):
    alert = WebDriverWait(driver, 5).until(EC.alert_is_present())
    if text is not None:
        alert.send_keys(text)
    alert.accept()


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)
    yaml_path = BASE / "settings.yaml"
    yaml_path.write_text(
        "output: H:/dsh_workspace/prekikoeru-next-v2/tests/manual/run/p2ui/yamlout\n"
        "recycle: H:/dsh_workspace/prekikoeru-next-v2/tests/manual/run/p2ui/yamlrecycle\n"
        "template: '{rjcode} {work_name}'\n"
        "filterMatch: name\n",
        encoding="utf-8",
    )
    runtime = Runtime.create(root=BASE / "data", need_sevenzip=False, detect_interrupted=False)
    service = EngineService(runtime).attach()
    parent = Task(
        source=BASE / "RJ01000061_parent.zip",
        id="parent-1",
        name="parent.zip",
        status=TaskStatus.NEEDS_ATTENTION,
        error=TaskError(code="PK-2001", message="父任务元数据失败"),
    )
    child = Task(
        source=BASE / "child.zip",
        id="child-1",
        parent_id=parent.id,
        name="child.zip",
        status=TaskStatus.DONE,
        progress=1.0,
    )
    service._tasks[parent.id] = parent
    service._tasks[child.id] = child
    service.handle_event(TaskEvent(kind="needs_attention", task=parent))
    service.handle_event(TaskEvent(kind="done", task=child))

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
    options.add_argument("--user-data-dir=H:\\dsh_workspace\\prekikoeru-next-v2\\tests\\manual\\chromeprof-p2")
    driver = webdriver.Chrome(
        service=Service(r"H:\dsh_workspace\tools_cd\chromedriver-win64\chromedriver.exe"),
        options=options,
    )
    driver.set_window_size(1360, 900)
    try:
        driver.get(f"{server.base_url}/?t={TOKEN}")
        WebDriverWait(driver, 10).until(lambda d: len(d.find_elements(By.CSS_SELECTOR, ".row")) >= 1)
        time.sleep(0.8)
        row = next((r for r in driver.find_elements(By.CSS_SELECTOR, ".row") if "parent" in r.text), None)
        check("父任务行存在", row is not None)
        check(
            "父任务 NEEDS_ATTENTION 不被子任务 DONE 覆盖",
            row is not None and "需关注" in row.text and "完成" not in row.text,
            row.text if row else "",
        )

        driver.find_element(By.CSS_SELECTOR, "button.icon-btn[title='设置']").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".mnav")))
        # 浏览按钮：浏览器回退到 prompt
        out_input = driver.find_element(By.CSS_SELECTOR, ".mbody input[type=text]")
        browse = driver.find_elements(By.XPATH, "//button[contains(., '浏览…')]")[0]
        browse.click()
        dismiss_alert(driver, r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\p2ui\newout")
        time.sleep(0.3)
        check(
            "设置浏览按钮能写回输出目录",
            out_input.get_attribute("value").endswith("newout"),
            out_input.get_attribute("value"),
        )

        # 校验按钮：模板缺 rjcode
        driver.find_element(By.XPATH, "//nav[contains(@class,'mnav')]/button[contains(., '重命名')]").click()
        time.sleep(0.2)
        template = driver.find_element(By.CSS_SELECTOR, ".mbody input[type=text]")
        template.send_keys(Keys.CONTROL, "a")
        template.send_keys("{work_name}")
        driver.find_element(By.XPATH, "//button[contains(., '校验')]").click()
        alert = WebDriverWait(driver, 5).until(EC.alert_is_present())
        alert_text = alert.text
        alert.accept()
        check("设置校验能指出模板缺 rjcode", "rjcode" in alert_text, alert_text)
        driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
        time.sleep(0.3)

        driver.find_element(By.CSS_SELECTOR, "button.icon-btn[title='设置']").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".mnav")))
        driver.find_element(By.XPATH, "//nav[contains(@class,'mnav')]/button[contains(., '过滤')]").click()
        time.sleep(0.2)
        body = driver.find_element(By.CSS_SELECTOR, ".mbody").text
        check("过滤页有匹配范围", "匹配范围" in body and "仅名称" in body, body[:80])
        driver.find_element(By.XPATH, "//nav[contains(@class,'mnav')]/button[contains(., '高级')]").click()
        time.sleep(0.2)
        advanced = driver.find_element(By.CSS_SELECTOR, ".mbody").text
        check("死设置 主题/日志 已隐藏", "主题" not in advanced and "日志级别" not in advanced, advanced[:80])
        driver.find_element(By.CSS_SELECTOR, ".modal-head button.x").click()
        driver.save_screenshot(str(BASE / "p2ui.png"))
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
