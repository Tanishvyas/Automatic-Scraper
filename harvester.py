import time
import random
from playwright.sync_api import sync_playwright
from str import _fill_captcha_once, _save_captcha_for_training

def logger(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}")

def run_harvester():
    with sync_playwright() as p:
        count = 0
        while True:
            browser = None
            try:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    accept_downloads=True,
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0"
                )
                page = context.new_page()

                logger("Loading main organisation listing...")
                page.goto("https://eprocure.gov.in/eprocure/app?page=FrontEndTendersByOrganisation&service=page", timeout=60000)
                page.wait_for_load_state("networkidle")

                org_links = page.locator("table.list_table td a")
                org_links.first.wait_for(state="visible", timeout=15000)
                org_count = org_links.count()
                if org_count == 0:
                    continue
                
                random_org_idx = random.randint(0, min(org_count - 1, 20))
                logger(f"Clicking organization {random_org_idx + 1}...")
                org_links.nth(random_org_idx).click()
                page.wait_for_load_state("networkidle")

                tender_links = page.locator("table tr td:nth-child(5) a")
                tender_links.first.wait_for(state="visible", timeout=15000)
                tender_count = tender_links.count()
                if tender_count == 0:
                    continue
                    
                random_tender_idx = random.randint(0, tender_count - 1)
                logger(f"Clicking tender {random_tender_idx + 1}...")
                tender_links.nth(random_tender_idx).click()
                page.wait_for_load_state("networkidle")

                dl_link = page.locator("a[title='Download as zip file'], a:has-text('.pdf'), a[href*='download']").first
                
                try:
                    dl_link.wait_for(state="visible", timeout=5000)
                except Exception:
                    pass

                if dl_link.count() == 0 or not dl_link.is_visible():
                    logger("No direct download link found on this page. Restarting session...")
                    browser.close()
                    continue

                dl_link.click()
                page.wait_for_timeout(2000)

                while True:
                    status, submit, png, guess = _fill_captcha_once(page, logger, 1)
                    
                    if status in ("none", "noinput", "retry"):
                        break

                    if submit is not None:
                        submit.click()
                    else:
                        page.keyboard.press("Enter")
                        
                    page.wait_for_timeout(2000)

                    captcha_still_there = page.locator("#captchaImage, img[src*='captcha']").first
                    try:
                        is_visible = captcha_still_there.is_visible()
                    except Exception:
                        is_visible = False

                    if is_visible:
                        _save_captcha_for_training(png, guess, False)
                        count += 1
                        logger(f"Harvested sample #{count} (Wrong guess recorded)")
                        
                        try:
                            refresh_btn = page.locator("#captcha, button:has-text('Refresh')").first
                            if refresh_btn.count() > 0 and refresh_btn.is_visible():
                                refresh_btn.click()
                                page.wait_for_timeout(1500)
                            else:
                                logger("No refresh button found. Breaking loop to restart...")
                                break
                        except Exception:
                            break
                    else:
                        _save_captcha_for_training(png, guess, True)
                        count += 1
                        logger(f"Harvested sample #{count} (Correct guess recorded!)")
                        logger("Session burned by site. Cycling browser context...")
                        break

            except Exception as e:
                logger(f"Harvest loop encountered error: {e}")
            finally:
                if browser:
                    try:
                        browser.close()
                    except Exception:
                        pass
                time.sleep(2)

if __name__ == "__main__":
    run_harvester()