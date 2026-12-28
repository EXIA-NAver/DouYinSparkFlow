import traceback
from utils.logger import setup_logger
from utils.config import get_config, get_userData
from core.msg_builder import build_message, build_message_with_openai
from core.browser import get_browser
from playwright.sync_api import Response
import time
import json
from urllib.parse import urlparse


complates = {}

config = get_config()
userData = get_userData()
logger = setup_logger(level=config.get("logLevel", "Info"))
matchMode = config.get("matchMode", "nickname")
userIDDict = {}

def handle_response(response: Response):
    """
    只监听你要的那个接口响应
    """
    global userIDDict
    # 精准匹配目标接口 URL
    if "aweme/v1/creator/im/user_detail/" in response.url:
        # print(f"URL: {response.url}")
        # print(f"状态码: {response.status}")
        try:
            # 获取接口返回的 JSON 数据（就是你在 Network 里看到的内容）
            json_data = response.json()
            # print("\n📦 响应 JSON 数据：")
            # print(json.dumps(json_data, indent=4, ensure_ascii=False))
            for item in json_data.get("user_list", []):
                short_id = item.get("user", {}).get("ShortId")
                nickname = item.get("user", {}).get("nickname")
                user_id = item.get("user_id", "")
                userIDDict[str(short_id)] = {"nickname": nickname, "user_id": user_id}
        except Exception as e:
            tb = traceback.extract_tb(e.__traceback__)
            last = tb[-1]
            print(f"解析响应失败: {e}")
            print(f"文件: {last.filename}, 行号: {last.lineno}, 函数: {last.name}")


def retry_operation(name, operation, retries=3, delay=2, *args, **kwargs):
    """
    通用的重试逻辑
    :param name: 操作名称（用于日志记录）
    :param operation: 要执行的异步操作
    :param retries: 最大重试次数
    :param delay: 每次重试之间的延迟（秒）
    :param args: 传递给操作的参数
    :param kwargs: 传递给操作的关键字参数
    """
    for attempt in range(retries):
        try:
            return operation(*args, **kwargs)
        except Exception as e:
            if attempt < retries - 1:
                logger.warning(f"{name} 失败，正在重试第 {attempt + 1} 次，错误：{e}")
                time.sleep(delay)
            else:
                logger.error(f"{name} 失败，已达到最大重试次数，错误：{e}")
                raise


# 抖音 2026-12 把私信页从 semi-* 组件换成了 im-saas-*，新版选择器在前，旧版兜底
# 新版选择器来自 https://github.com/cosinXx/DouyinAuto-SparkFlow (MIT)
FRIENDS_TAB = (
    '#sub-app [class*="conversationFilterTagBartagItem"]',
    'xpath=//*[@id="sub-app"]/div/div/div[1]/div[2]',
)
CONVERSATION_ITEM = (
    '#sub-app [data-e2e="conversation-item"]',
    'xpath=//*[@id="sub-app"]/div/div[1]/div[2]/div[2]//div[contains(@class, "semi-list-item-body semi-list-item-body-flex-start")]',
)
SCROLL_CONTAINER = (
    '#sub-app .conversationConversationListwrapper',
    'xpath=//*[@id="sub-app"]/div/div[1]/div[2]/div[2]/div/div/div[3]/div/div/div/ul/div',
)
CHAT_INPUT = (
    '#sub-app [contenteditable="true"][data-placeholder="发送消息"]',
    'xpath=//div[contains(@class, "chat-input-")]',
)
NICKNAME = '.conversationConversationItemtitle, span[class*="item-header-name-"]'
SEND_BUTTON = '#sub-app .e2e-send-msg-btn, #sub-app [class*="publishBtn"]'


def pick_selector(page, name, candidates, timeout=None, new_only=15):
    """返回页面上实际存在的选择器；前 new_only 秒只认新版，避免加载途中误命中旧版。"""
    timeout = (timeout or config["browserTimeout"]) / 1000
    start = time.time()
    while True:
        elapsed = time.time() - start
        usable = candidates[:1] if elapsed < min(new_only, timeout / 2) else candidates
        for selector in usable:
            if page.locator(selector).count() > 0:
                return selector
        if elapsed >= timeout:
            raise RuntimeError(f"等待{name}超时。{describe_page(page)}")
        time.sleep(0.5)


def describe_page(page):
    """区分「登录失效」和「页面改版」。日志是公开的，只输出判断结果，不输出页面内容。"""
    path = urlparse(page.url).path
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except Exception:
        text = ""
    if "login" in path or "following/chat" not in path or any(
        mark in text for mark in ("扫码登录", "验证码登录", "密码登录")
    ):
        return f"判断：登录已失效，请更新 COOKIES（当前页面 {path}）"
    if any(mark in text for mark in ("安全验证", "滑块", "拖动")):
        return f"判断：触发了抖音安全验证（当前页面 {path}）"
    return f"判断：没有看到登录页，可能是页面再次改版或加载过慢（当前页面 {path}）"


def send_message(page, chat_input, message):
    """发送一条消息。只输入一次，不会重发；返回输入框是否已清空（即发送成功）。"""
    lines = message.split("\\n")

    placeholder = chat_input.get_attribute("data-placeholder") or "发送消息"
    # 输入文字后 data-placeholder 会消失，改用不依赖它的定位；若匹配到多个会直接报错，不会乱发
    chat_input = page.locator('#sub-app [contenteditable="true"]:visible')

    def is_empty():
        # 富文本框清空后可能残留零宽字符或占位文字
        text = chat_input.inner_text()
        for char in ("\u200b", "\ufeff"):
            text = text.replace(char, "")
        return text.strip() in ("", placeholder)

    chat_input.click()
    page.keyboard.press("ControlOrMeta+A")
    page.keyboard.press("Backspace")
    for i, line in enumerate(lines):
        chat_input.type(line)
        if i < len(lines) - 1:
            chat_input.press("Shift+Enter")
    time.sleep(0.5)
    if is_empty():
        raise RuntimeError("消息没有输入到聊天框")

    chat_input.press("Enter")
    time.sleep(3)
    if is_empty():
        return True
    button = page.locator(SEND_BUTTON).first
    if button.count() > 0 and button.is_visible():
        button.click(timeout=5000)
        time.sleep(3)
    return is_empty()


def scroll_and_select_user(page, username, targets):
    """尝试滚动并查找用户名"""
    # [修复] 使用模糊匹配 no-more-tip- 前缀，不再依赖精确哈希后缀
    # 同时增加文本匹配作为兜底
    no_more_selector = 'xpath=//div[contains(@class, "no-more-tip-")]'
    loading_selector = 'xpath=//div[contains(@class, "semi-spin")]'

    logger.debug(f"账号 {username} 开始查找目标好友列表")
    logger.debug(f"账号 {username} 目标好友列表: {targets}")

    logger.debug(f"账号 {username} 点击进入好友标签页")
    # 点击好友标签页
    friends_tab_selector = pick_selector(page, "好友标签页", FRIENDS_TAB)
    page.locator(friends_tab_selector).first.click()

    logger.debug(f"账号 {username} 进入好友列表页面")

    # 确保第一个好友元素加载完成，点击以激活列表
    target_selector = pick_selector(page, "好友列表", CONVERSATION_ITEM)
    page.locator(target_selector).first.click()
    scrollable_friends_selector = pick_selector(page, "好友列表滚动区域", SCROLL_CONTAINER)

    logger.debug(f"账号 {username} 已激活好友列表，开始滚动查找目标好友")

    time.sleep(config["friendListTimeout"] / 1000)  # 等待好友列表加载

    found_targets = set()
    # [修改] 复制一份目标列表用于追踪进度
    remaining_targets = set(targets)

    # [修复] 新增：连续空滚动计数器（滚动后没有发现新好友的次数）
    empty_scroll_count = 0
    MAX_EMPTY_SCROLLS = 10  # 连续10次滚动没有新好友，认为到底了

    while True:
        # 查找所有目标元素
        target_elements = page.locator(target_selector).all()

        # [修复] 记录本轮循环前已发现的好友数，用于判断是否有新发现
        prev_found_count = len(found_targets)

        for element in target_elements:
            try:
                # 查找子元素 span，模糊匹配 class
                span = element.locator(NICKNAME).first
                targetName = span.inner_text(timeout=3000).strip()

                if targetName in found_targets:
                    continue  # 已处理过，跳过
                found_targets.add(targetName)

                logger.debug(f"账号 {username} 找到好友 {targetName}")
                # 检查是否是目标用户名
                if matchMode == "short_id":
                    targetSymbol = next((sid for sid, info in userIDDict.items() if info.get("nickname") == targetName), None)
                else:
                    targetSymbol = targetName

                if targetSymbol in targets:
                    element.click()
                    if matchMode == "short_id":
                        logger.debug(
                            f"账号 {username} 选中目标好友 {targetName} 准备开始交互"
                        )
                    else:
                        logger.debug(
                            f"账号 {username} 选中目标好友 {targetName} (ShortId: {targetSymbol}) 准备开始交互"
                        )
                    yield targetName
                    
                    # [修改] 标记已找到，如果全找到了直接退出
                    if targetSymbol in remaining_targets:
                        remaining_targets.remove(targetSymbol)
                    if len(remaining_targets) == 0:
                        logger.debug(f"账号 {username} 所有目标好友均已找到，停止搜索")
                        return
                    break
            except Exception as e:
                traceback.print_exc()
        else:
            # [修复] 检查本轮是否有新好友被发现
            new_found = len(found_targets) > prev_found_count
            if new_found:
                empty_scroll_count = 0  # 有新发现，重置计数器
            else:
                empty_scroll_count += 1  # 无新发现，递增计数器

            # [修复] 状态检测逻辑（多重兜底）
            
            # 1. 检查是否到底（"没有更多了" —— 使用模糊类名匹配）
            if page.locator(no_more_selector).count() > 0:
                logger.info(f"账号 {username} 检测到'没有更多了'标志，已到达底部")
                if len(remaining_targets) > 0:
                    logger.warning(f"账号 {username} 搜索结束，仍有以下好友未找到: {remaining_targets}")
                break

            # 2. [修复] 检查连续空滚动次数，防止死循环
            if empty_scroll_count >= MAX_EMPTY_SCROLLS:
                logger.warning(f"账号 {username} 连续 {MAX_EMPTY_SCROLLS} 次滚动未发现新好友，判定已到达底部")
                if len(remaining_targets) > 0:
                    logger.warning(f"账号 {username} 搜索结束，仍有以下好友未找到: {remaining_targets}")
                break

            # 3. 检查是否正在加载
            if page.locator(loading_selector).count() > 0:
                logger.debug(f"账号 {username} 列表正在加载中 (Loading)...")
                time.sleep(1.5) # 给加载留点时间
                # 不 break，继续去滚动以触发后续内容

            # 4. 滚动容器
            scrollable_element = page.locator(
                scrollable_friends_selector
            ).first.element_handle()
            
            if scrollable_element:
                # [修复] 记录滚动前的 scrollTop，用于检测是否真的滚动了
                scroll_top_before = page.evaluate(
                    "(element) => element.scrollTop", scrollable_element
                )
                
                page.evaluate(
                    "(element) => element.scrollTop += 800", scrollable_element
                )
                
                # [修复] 检测滚动后的 scrollTop
                time.sleep(0.3)
                scroll_top_after = page.evaluate(
                    "(element) => element.scrollTop", scrollable_element
                )
                
                if scroll_top_before == scroll_top_after:
                    # scrollTop 没有变化，说明已经到底了
                    empty_scroll_count += 2  # 加速判定到底
                    logger.debug(f"账号 {username} scrollTop 未变化 ({scroll_top_before})，可能已到底 (空滚动计数: {empty_scroll_count}/{MAX_EMPTY_SCROLLS})")
                else:
                    logger.debug(f"账号 {username} 滚动好友列表以加载更多好友 (scrollTop: {scroll_top_before} -> {scroll_top_after})")
                
                time.sleep(1.5)
            else:
                logger.error(f"账号 {username} 未找到滚动容器，退出")
                break


def do_user_task(browser, username, cookies, targets):
        context = browser.new_context()  # 每个任务使用独立的上下文
        context.set_default_navigation_timeout(config["browserTimeout"])  # 设置导航超时时间为 120 秒
        context.set_default_timeout(config["browserTimeout"])  # 设置所有操作的默认超时时间为 120 秒

        page = context.new_page()
        
        if matchMode == "short_id":  # 使用抖音号进行匹配
            page.on("response", handle_response)
        
        # 打开抖音创作者中心
        retry_operation(
            "打开抖音创作者中心",
            page.goto,
            retries=config["taskRetryTimes"],
            delay=5,
            url="https://creator.douyin.com/",
        )
        # 注入 Cookie
        context.add_cookies(cookies)

        # 导航到消息页面
        retry_operation(
            "导航到消息页面",
            page.goto,
            retries=config["taskRetryTimes"],
            delay=5,
            url="https://creator.douyin.com/creator-micro/data/following/chat",
        )

        logger.debug(f"账号 {username} 开始发送消息")
        # 滚动并选择用户
        sent = 0
        for friend in scroll_and_select_user(page, username, targets):
            logger.debug(f"账号 {username} 已选中好友 {friend}")
            time.sleep(2)  # 等聊天窗口切换到该好友，避免发到上一个会话
            chat_input_selector = pick_selector(page, "聊天输入框", CHAT_INPUT)
            message = build_message()
            logger.debug(f"账号 {username} 准备发送消息给好友 {friend}：\n\t{message}")
            if send_message(page, page.locator(chat_input_selector).first, message):
                sent += 1
                logger.info(f"账号 {username} 第 {sent} 位好友发送成功")
            else:
                logger.error(f"账号 {username} 有一位好友的消息未能确认发出，已跳过，不重发")
            time.sleep(2)  # 发送完等待一会儿

        logger.info(f"账号 {username} 共 {len(set(targets))} 位目标好友，成功 {sent} 位")
        if sent < len(set(targets)):
            raise RuntimeError("有好友未发送成功：请检查昵称是否已更改，或把 LOG_LEVEL 设为 Debug 查看")

        context.close()  # 任务完成后关闭上下文


def runTasks():
    playwright, browser = get_browser()
    try:
        # 检查是否启用多任务和任务数量
        # 创建信号量以限制并发任务数量
        logger.info("开始执行任务")
        logger.debug(f"当前配置如下：")
        logger.debug(f"消息模板: {config.get('messageTemplate', '未找到消息模板')}")
        logger.debug(f"一言类型: {config['hitokotoTypes']}")
        for user in userData:
            logger.debug(f"用户: {user.get('username', '未知用户')}, 目标好友: {user['targets']}")

        for user in userData:
            cookies = user["cookies"]
            targets = user["targets"]
            complates[user["unique_id"]] = []  # 初始化该用户的已完成列表
            username = user.get("username", "未知用户")
            logger.info(f"开始处理账号 {username}")
            # 创建任务
            do_user_task(browser, username, cookies, targets)
            logger.info(f"账号 {username} 任务完成")
    finally:
        # 关闭浏览器实例
        browser.close()
        
        playwright.stop()
