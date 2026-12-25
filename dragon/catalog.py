"""步骤清单。写在这里的顺序就是默认顺序。除“底座”负责人外不要改。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sph.steps.gift import DAY, EACH, PARTNERS, PRICES, RENAMED
from sph.steps.trials import GROUPS

from .watchdog import VALID_ON_FAIL, StepPolicy

TIER = ('沿用游戏所选', '一阶', '二阶', '三阶', '四阶', '五阶', '六阶')
YIELDS = {'实战锻炼': '角色经验', '动机分析': '武器经验', '资金筹集': '盎司'}


@dataclass(frozen=True)
class Param:
    key: str
    label: str
    kind: str                   # bool / int / choice
    default: Any
    hint: str = ''
    low: int = 0
    high: int = 0
    step: int = 1
    choices: tuple = ()         # ((值, 显示文字), ...)
    renamed: tuple = ()         # ((旧值, 新值), ...)：旧设置里的值换了叫法


@dataclass(frozen=True)
class StepSpec:
    id: str
    name: str
    hint: str
    params: tuple[Param, ...] = ()
    timeout_min: int = 15       # 超过就判失败，继续下一项
    spends: str = ''            # '' / energy 体力 / idle 空闲行程 / gift 礼物和游戏币
    default_on: bool = True
    locked: bool = False        # 内置步骤：每次一条龙都先做，不显示在清单里
    remember: bool = True       # 成功后今天不再重复做
    on_fail: str = 'continue'   # 失败策略默认：stop / skip / continue
    max_retries: int = 0        # 引擎层额外重试次数（花资源步骤始终强制 0）
    stuck_window_s: float = 180.0
    depends_on: tuple[str, ...] = ()


_DUNGEONS = tuple((name, f'{group} · ' + (f'{YIELDS[name]} · {name}' if name in YIELDS else name)) for group, names in GROUPS.items() for name in names)
_WEEKLY = tuple((name, name) for name in GROUPS['重案回顾'])

STEPS = (
    StepSpec('launch', '启动游戏', '打开官方启动器并进入大世界', timeout_min=30, locked=True, remember=False,
             on_fail='stop', stuck_window_s=600.0),
    StepSpec('survey', '资源盘点', '先看体力和空闲行程（兑换券），算好今天打几次、开几局，不够一份的步骤直接跳过',
             timeout_min=5, locked=True, remember=False, stuck_window_s=120.0, depends_on=('launch',)),
    StepSpec('training', '清体力', '先打周本，再用剩下的体力刷默认副本', (
        Param('weekly', '优先周本', 'bool', True, '重案回顾每周领 3 次，每次 60 体力，不够 60 跳过'),
        Param('weekly_name', '周本', 'choice', '永恒与瞬息', choices=_WEEKLY),
        Param('weekly_tier', '周本难度', 'choice', 0, choices=tuple(enumerate(TIER))),
        Param('weekly_from', '周本从周几开始', 'int', 1, '1 是周一，7 是周日', 1, 7, 1),
        Param('name', '默认副本', 'choice', '资金筹集', '首次要先手动跑到入口解锁传送', choices=_DUNGEONS),
        Param('tier', '难度', 'choice', 0, choices=tuple(enumerate(TIER))),
        Param('double', '优先领双倍', 'bool', True, '先按 60 领，不够 60 再按 30 领'),
        Param('reserve', '保留体力', 'int', 0, '开打前余额减去它够一份才打', 0, 210, 10),
        Param('auto_combat', '自动战斗', 'bool', True),
    ), timeout_min=90, spends='energy', stuck_window_s=300.0, depends_on=('launch',)),
    StepSpec('estate', '房产派遣', '收取地产收益，领取协助奖励并重新派遣', timeout_min=6,
             stuck_window_s=120.0, depends_on=('launch',)),
    StepSpec('coffee', '咖啡工坊', '制作咖啡，可用空闲行程换钱币', (
        Param('mode', '模式', 'choice', 'daily', choices=(('daily', '日常末关'), ('peak', '峰值营业'))),
        Param('claim', '领取奖励', 'bool', True, '消耗空闲行程，日常末关每局 20 点。空闲行程每天恢复'),
        Param('rounds', '最多局数', 'int', 1, '', 1, 15),
        Param('budget', '空闲行程上限', 'int', 20, '只在领取奖励时生效', 20, 300, 20),
    ), timeout_min=60, spends='idle', default_on=False, stuck_window_s=180.0, depends_on=('launch',)),
    StepSpec('vine', '红藤秘弈', '自动打牌', (
        Param('mode', '打法', 'choice', 'repeat',
              choices=(('repeat', '重复当前关卡'), ('continuous', '连续挑战'), ('advance', '逐关挑战'))),
        Param('rounds', '开局次数', 'int', 1, '连续挑战模式下不限局数，按 F8 停止', 1, 99),
        Param('claim', '领取奖励', 'bool', False, '开启后会消耗空闲行程'),
        Param('budget', '空闲行程上限', 'int', 5, '只在领取奖励时生效', 5, 300, 5),
        Param('retry_loss', '输了重试', 'bool', True),
    ), timeout_min=90, spends='idle', default_on=False, stuck_window_s=300.0, depends_on=('launch',)),
    StepSpec('gift', '同谋赠礼', '每个同谋每天最多收 3 份；按第 1～3 位顺序送，礼物不够就去商店买几个，再回来接着送', (
        Param('tier', '送什么', 'choice', 'gold', choices=(('gold', '金色'), ('purple', '紫色'), ('blue', '蓝色')),
              hint='金色和紫色只送对方喜欢的'),
        Param('each', '每人几份', 'int', EACH, '今天已经送过的也算在内', 1, EACH),
        Param('restock', '缺货时去商店补买', 'bool', True, '花游戏币，金色 10000 一个，紫色 2000 一个；蓝色不补买'),
        Param('coins', '补买最多花', 'int', DAY * PRICES['gold'], '', 0, DAY * PRICES['gold'], PRICES['purple']),
        Param('first', '第 1 位同谋', 'choice', PARTNERS[0], choices=tuple((n, n) for n in PARTNERS), renamed=RENAMED),
        Param('second', '第 2 位同谋', 'choice', '', choices=(('', '不选'), *((n, n) for n in PARTNERS)), renamed=RENAMED),
        Param('third', '第 3 位同谋', 'choice', '', choices=(('', '不选'), *((n, n) for n in PARTNERS)), renamed=RENAMED),
    ), timeout_min=45, spends='gift', default_on=False, stuck_window_s=180.0, depends_on=('launch',)),
    StepSpec('rewards', '领取日常奖励', '活跃度、侦探行令、阶段计划、邮件，建议放最后', (
        Param('mail', '领邮件', 'bool', True, '只点「领取全部」，不删邮件'),
        Param('coffee', '活跃不够时做一局咖啡', 'bool', False,
              '活跃不到 100、今天的空闲行程任务还没做时，做一局峰值营业，花 10 点空闲行程（+30）'),
        Param('consumable', '活跃不够时用 1 个绿色消耗品', 'bool', False,
              '活跃不到 100、今天有“使用任意 1 个消耗品”任务时用 1 个；一样就够时优先用它，省下空闲行程'),
    ), timeout_min=20, stuck_window_s=120.0, depends_on=('launch',)),
    StepSpec('hotel', '希尔伯特旅馆', '本周积分没到 3000 就连着打，打满后领每周报酬；打的时候会占用鼠标', (
        Param('level', '层级', 'choice', 'glory',
              choices=(('glory', '辉煌岁月'), ('whisper', '窃语与秘辛'), ('modern', '摩登时代'))),
        Param('difficulty', '难度', 'choice', 0,
              choices=((0, '沿用游戏所选'), (1, 'I'), (2, 'II'), (3, 'III'), (4, 'IV'), (5, 'V'))),
        Param('runs', '最多打几局', 'int', 3, '一局 1000 分，一周打满要 3 局；拿满会提前停，没打满下次接着打', 1, 5),
        Param('claim', '打满后领每周报酬', 'bool', True, '到 3000 分才去领，六档一起领'),
        Param('minutes', '每局最多多少分钟', 'int', 60, '超时就停在原处，不退出客房', 20, 120, 10),
        Param('heal', '补给房里恢复生命值', 'bool', True, '血不满时去回血桌'),
        Param('shop', '补给房里买东西', 'bool', True, '只花这一局的招待券，退房后本来也会作废'),
        Param('assist', '战斗里及时放助战', 'bool', True, '左下角有次数就按 2、3、4，让队友放奇袭'),
        Param('incentive', '消耗精力领住宿激励', 'bool', False, '默认关闭；开启后遇到住宿激励宝箱时消耗精力领奖，精力不足自动跳过'),
        Param('incentive_double', '优先双倍领取', 'bool', False, '精力够 120 且未超每局上限时领双倍，否则按 60 单倍领'),
        Param('incentive_budget', '每局精力上限', 'int', 60, '每局在住宿激励里最多花多少精力', 60, 240, 60),
    ), timeout_min=300, default_on=False, stuck_window_s=300.0, depends_on=('launch',)),
)
BY_ID = {s.id: s for s in STEPS}


def defaults(step_id: str) -> dict[str, Any]:
    return {p.key: p.default for p in BY_ID[step_id].params}


def step_policy(step_id: str, on_fail_override: str = '') -> StepPolicy:
    """返回指定步骤的默认 StepPolicy，支持界面/配置覆盖 on_fail。"""
    spec = BY_ID[step_id]
    on_fail = on_fail_override if on_fail_override in VALID_ON_FAIL else spec.on_fail
    return StepPolicy(
        on_fail=on_fail,
        max_retries=spec.max_retries,
        timeout_min=spec.timeout_min,
        spends_resource=bool(spec.spends),
        stuck_window_s=spec.stuck_window_s,
        depends_on=spec.depends_on,
    )
