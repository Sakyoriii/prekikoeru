"""标签排序/替换（tags_order）在 Web 设置里的往返转换测试。"""

from __future__ import annotations

import json
import shutil
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(r"H:\dsh_workspace\prekikoeru-next-v2")
WEB = Path(r"H:\dsh_workspace\web\dist\index.html")
sys.path.insert(0, str(ROOT / "src"))

from prekikoeru.app.runtime import Runtime  # noqa: E402
from prekikoeru.engine.server import EngineServer  # noqa: E402
from prekikoeru.engine.service import EngineService  # noqa: E402

from selenium import webdriver  # noqa: E402
from selenium.webdriver.chrome.options import Options  # noqa: E402
from selenium.webdriver.chrome.service import Service  # noqa: E402
from selenium.webdriver.common.by import By  # noqa: E402
from selenium.webdriver.support import expected_conditions as EC  # noqa: E402
from selenium.webdriver.support.ui import WebDriverWait  # noqa: E402

BASE = Path(r"H:\dsh_workspace\prekikoeru-next-v2\tests\manual\run\uitags")
PORT = 8814
TOKEN = "uitags"

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass


def api(path):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", headers={"X-PK-Token": TOKEN})
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    if BASE.exists():
        shutil.rmtree(BASE)
    BASE.mkdir(parents=True)

    runtime = Runtime.create(root=BASE / "data", need_sevenzip=False, detect_interrupted=False)
    runtime.config.paths.output = str(BASE / "out")
    runtime.config.renaming.tags_order = [["标签2", "替换2"], "标签1", "标签3"]
    service = EngineService(runtime)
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
    options.add_argument("--user-data-dir=H:\\dsh_workspace\\prekikoeru-next-v2\\tests\\manual\\chromeprof3")
    driver = webdriver.Chrome(
        service=Service(r"H:\dsh_workspace\tools_cd\chromedriver-win64\chromedriver.exe"),
        options=options,
    )
    driver.set_window_size(1280, 860)
    try:
        driver.get(f"{server.base_url}/?t={TOKEN}")
        WebDriverWait(driver, 10).until(EC.presence_of_element_located((By.CSS_SELECTOR, ".row, .queue")))
        time.sleep(0.8)
        driver.find_element(By.CSS_SELECTOR, "button.icon-btn[title='设置']").click()
        WebDriverWait(driver, 5).until(EC.visibility_of_element_located((By.CSS_SELECTOR, ".mnav")))
        driver.find_element(By.XPATH, "//nav[contains(@class,'mnav')]/button[contains(., '重命名')]").click()
        time.sleep(0.3)
        areas = driver.find_elements(By.CSS_SELECTOR, ".mbody textarea")
        print("textarea count:", len(areas))
        value = areas[0].get_attribute("value") if areas else None
        print("UI textarea:", repr(value))
        print("engine before:", api("/api/snapshot")["settings"]["tagsOrder"])
        print("has_arrow_in_ui:", "=>" in (value or ""))

        driver.find_element(By.XPATH, "//button[contains(., '保存')]").click()
        time.sleep(1.0)
        after = api("/api/snapshot")["settings"]["tagsOrder"]
        print("engine after save:", after)
        print("preserved_pair:", after == [["标签2", "替换2"], "标签1", "标签3"])
        driver.save_screenshot(str(BASE / "uitags.png"))
    finally:
        driver.quit()
        server.stop()
        runtime.close()


if __name__ == "__main__":
    main()
