"""游戏客户端语言抽象（OCR / 正则词包）。

默认使用 zh_CN（简体中文，与现有 sph/pages.py 和各步骤完全一致），
同时提供 en_US 英文客户端起始词包，便于后续按客户端语言扩展识别规则，
而不改动现有中文客户端的任何行为。
"""
from __future__ import annotations

from dataclasses import dataclass
import threading

SUPPORTED_CLIENT_LANGS: tuple[str, ...] = ('zh_CN', 'en_US')
DEFAULT_CLIENT_LANG: str = 'zh_CN'


@dataclass(frozen=True)
class ClientKeywordPack:
    """某个游戏客户端语言对应的 OCR 关键词与正则词包。"""

    lang: str
    name: str
    pages: dict[str, tuple[str, ...]]
    buttons: dict[str, str]
    guards: dict[str, str]
    dungeons: dict[str, tuple[str, ...]]


ZH_CN_PACK = ClientKeywordPack(
    lang='zh_CN',
    name='简体中文',
    pages={
        'title': ('CLICK|START', '^公告$', '^退出$'),
        'loading': ('编译着色器|正在加载|资源校验|校验资源|检查资源|资源下载|解压中|连接服务器', '^连接中', '重归白银城'),
        'login': ('登录', '手机号|验证码|扫码|键登录|其他账号'),
        'menu': ('脱离卡死',),
        'todo': ('待办事项',),
        'roam': ('待办事项', '城中漫游'),
        'trials': ('待办事项', '^历练'),
        'trial': ('进入历练', '消耗'),
        'plan': ('阶段计划',),
        'estate': ('城市地产',),
        'mail': ('邮[件箱]',),
        'pass': ('[侦债]探行令',),
        'shop': ('银河商港',),
        'affairs': ('城中动向|万能事务', '咖啡工坊', '红藤秘弈'),
        'city': ('城中动向',),
        'settings': ('^设置$',),
        'cafe_levels': ('咖啡工坊', '日常营业'),
        'cafe': ('咖啡豆|杯型|配料|奶泡', '下一步|完成'),
        'vine_levels': ('红藤秘弈', '关卡选择'),
        'vine_table': ('知情者', '^出牌'),
        'hotel_incentive': ('住宿激励', '消耗精力获得住宿激励'),
        'gift_bag': ('赠送礼物', '今日?可接?受'),
        'paused': ('暂停中',),
        'battle_pause': ('暂停中', '^退出战斗$'),
    },
    buttons={
        'confirm': '^(确定|确认|跳过|放弃领取)$',
        'retry': '^(重试|重连|重新连接|再试一次|确认|确定)$',
        'refuse': '^(拒绝|忽略|暂不|暂不接受)$',
        'accept': '^(接受|同意|加入|前往)$',
        'close': '^(关闭|我知道了|知道了|点击空白(处|区域)关闭)$',
        'claim_all': '领取全部',
        'claim_reward': '^领取奖励$',
        'skip_exit': '^跳过(并退出)?$',
        'exit': '^退出$',
        'challenge': '^挑战$',
        'again': '^(再来一次|重新挑战)$',
        'enter_trial': '进入历练',
        'tap_blank': '点击空白|点击空处|点击任意处|点击屏幕',
        'use': '^使用$',
    },
    guards={
        'costs': '购买|支付|充值|消耗|花费|兑换|解锁|精力|体力|[¥￥]',
        'review': '隐私政策|用户协议|年龄确认|更新失败|网络错误|版本过低|维护中|停服维护|其他设备',
    },
    dungeons={
        '日常筹备': ('资金筹集', '实战锻炼', '动机分析'),
        '潜质探索': ('燃烧实验', '凝结实验', '电激实验', '重力实验', '辐射实验', '纯化实验', '腐化实验'),
        '行装整顿': ('狼王的狩猎', '督察的管制', '乱党的骚动', '滚石的炮火', '异国的挑战', '骑士的决斗', '飞驰的灯影', '逃犯的计谋'),
        '手法积累': ('英雄的道路', '护卫的刚韧', '凶手的执意', '亡者的谕示', '救星的援手', '证人的裁决'),
        '重案回顾': ('永恒与瞬息', '告别与焚毁'),
    },
)

EN_US_PACK = ClientKeywordPack(
    lang='en_US',
    name='English',
    pages={
        'title': ('CLICK|START', '^Notice$', '^Exit$'),
        'loading': ('Compiling|Loading|Verifying|Checking|Downloading|Extracting|Connecting', '^Connecting'),
        'login': ('Log ?In|Sign ?In', 'Phone|Verification|QR|Switch Account'),
        'menu': ('Unstuck',),
        'todo': ('To-?Do|Daily Tasks',),
        'roam': ('City Roam',),
        'trials': ('^Trials?$',),
        'trial': ('Enter Trial', 'Cost|Stamina'),
        'plan': ('Stage Plan',),
        'estate': ('City Estate|Estate',),
        'mail': ('^Mail$',),
        'pass': ('Detective Pass',),
        'shop': ('Galaxy Port|Shop',),
        'affairs': ('City Affairs|Affairs', 'Coffee Workshop', 'Red Vine'),
        'city': ('City Trends|City News',),
        'settings': ('^Settings$',),
        'cafe_levels': ('Coffee Workshop', 'Daily Business'),
        'cafe': ('Beans|Cup|Topping|Foam', 'Next|Finish'),
        'vine_levels': ('Red Vine', 'Stage Select'),
        'vine_table': ('Informant', '^Play'),
        'hotel_incentive': ('Stay Incentive', 'Stamina'),
        'gift_bag': ('Give Gift|Send Gift', 'Today'),
        'paused': ('Paused',),
        'battle_pause': ('Paused', '^Exit Battle$'),
    },
    buttons={
        'confirm': '^(Confirm|OK|Skip|Abandon)$',
        'retry': '^(Retry|Reconnect|Try Again|Confirm|OK)$',
        'refuse': '^(Decline|Ignore|Later|Refuse)$',
        'accept': '^(Accept|Agree|Join|Go)$',
        'close': '^(Close|Got it|OK|Tap anywhere to close)$',
        'claim_all': 'Claim All',
        'claim_reward': '^Claim Rewards?$',
        'skip_exit': '^Skip( & Exit)?$',
        'exit': '^Exit$',
        'challenge': '^Challenge$',
        'again': '^(Play Again|Retry|Challenge Again)$',
        'enter_trial': 'Enter Trial',
        'tap_blank': 'Tap anywhere|Click anywhere|Tap to continue',
        'use': '^Use$',
    },
    guards={
        'costs': 'Purchase|Buy|Pay|Top[- ]?Up|Spend|Cost|Exchange|Unlock|Stamina|[$€£¥]',
        'review': 'Privacy Policy|User Agreement|Age|Update Failed|Network Error|Maintenance|Another Device',
    },
    dungeons={
        'Daily Prep': ('Fundraising', 'Combat Drill', 'Motive Analysis'),
        'Case Review': ('Eternity & Instant', 'Farewell & Ashes'),
    },
)

_LOCK = threading.RLock()
_PACKS: dict[str, ClientKeywordPack] = {
    'zh_CN': ZH_CN_PACK,
    'en_US': EN_US_PACK,
}
_CLIENT_LANG: str = DEFAULT_CLIENT_LANG


def _normalize_client_lang(lang: str | None) -> str | None:
    if not isinstance(lang, str):
        return None
    cleaned = lang.strip()
    if cleaned in _PACKS:
        return cleaned
    low = cleaned.lower().replace('-', '_')
    if low in ('zh', 'zh_cn', 'zh_hans'):
        return 'zh_CN'
    if low in ('en', 'en_us', 'en_gb'):
        return 'en_US'
    return None


def get_client_lang() -> str:
    """返回当前游戏客户端语言代码。"""
    with _LOCK:
        return _CLIENT_LANG


def set_client_lang(lang: str) -> str:
    """设置游戏客户端语言代码；未注册语言抛出 ValueError。"""
    global _CLIENT_LANG
    with _LOCK:
        norm = _normalize_client_lang(lang)
        if norm is None or norm not in _PACKS:
            raise ValueError(f'Unsupported client language: {lang!r}')
        _CLIENT_LANG = norm
        return _CLIENT_LANG


def register_pack(pack: ClientKeywordPack) -> None:
    """注册或覆盖一个游戏客户端语言词包。"""
    if not isinstance(pack, ClientKeywordPack) or not pack.lang:
        raise ValueError('pack must be a ClientKeywordPack with non-empty lang')
    with _LOCK:
        _PACKS[pack.lang] = pack


def get_pack(lang: str | None = None) -> ClientKeywordPack:
    """获取指定（或当前）游戏客户端语言的词包；未知时回退 zh_CN。"""
    with _LOCK:
        target = _CLIENT_LANG if lang is None else _normalize_client_lang(lang)
        if target and target in _PACKS:
            return _PACKS[target]
        return _PACKS[DEFAULT_CLIENT_LANG]


def page_keywords(page_id: str, lang: str | None = None) -> tuple[str, ...]:
    """返回某页面在指定客户端语言下的 OCR 关键词，缺失时回退 zh_CN。"""
    pack = get_pack(lang)
    if page_id in pack.pages:
        return pack.pages[page_id]
    return _PACKS[DEFAULT_CLIENT_LANG].pages.get(page_id, ())


def button_pattern(button_id: str, lang: str | None = None) -> str:
    """返回某按钮在指定客户端语言下的正则模式，缺失时回退 zh_CN。"""
    pack = get_pack(lang)
    if button_id in pack.buttons:
        return pack.buttons[button_id]
    return _PACKS[DEFAULT_CLIENT_LANG].buttons.get(button_id, '')


def guard_pattern(guard_id: str, lang: str | None = None) -> str:
    """返回安全拦截（付费/维护等）正则模式，缺失时回退 zh_CN。"""
    pack = get_pack(lang)
    if guard_id in pack.guards:
        return pack.guards[guard_id]
    return _PACKS[DEFAULT_CLIENT_LANG].guards.get(guard_id, '')
