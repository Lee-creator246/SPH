"""跑完复核（reward_check）：只把误判为 done 的记录降级为 partial / retry，绝不升级。不能导入 PySide6。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from .contracts import RecordStatus, RunContext, Status, StepResult
from .store import Progress

ACTIVITY_TARGET = 100


@dataclass(frozen=True)
class RewardObservation:
    """整条跑完后（或步骤结束时收集）的奖励与派遣状态观测。"""
    activity: int | None = None
    activity_checked: bool = False
    estate_in_progress: bool = False
    assist_total: int | None = None
    assist_finished: int | None = None
    assist_redispatched: bool | None = None
    mail_red_dot: bool | None = None


def judge_rewards(activity: int | None) -> tuple[RecordStatus, str]:
    """活跃度判定：读不出 -> retry；< 100 -> partial；>= 100 -> done。"""
    if activity is None:
        return RecordStatus.RETRY, '活跃度未读出，不记完成'
    if activity < ACTIVITY_TARGET:
        return RecordStatus.PARTIAL, f'活跃度 {activity}/{ACTIVITY_TARGET}，未满 {ACTIVITY_TARGET}'
    return RecordStatus.DONE, f'活跃度 {activity}/{ACTIVITY_TARGET}'


def judge_estate(
    in_progress: bool = False,
    *,
    total: int | None = None,
    finished: int | None = None,
    redispatched: bool | None = None,
) -> tuple[RecordStatus, str]:
    """房产派遣判定：协助仍在进行中或未全部完成 -> partial；否则 -> done。"""
    if in_progress:
        return RecordStatus.PARTIAL, '协助仍在进行中，稍后再收'
    if total is not None and finished is not None and finished < total:
        return RecordStatus.PARTIAL, f'协助完成 {finished}/{total}，仍在进行中'
    if redispatched is False:
        return RecordStatus.PARTIAL, '协助已收但未重新派遣'
    return RecordStatus.DONE, '房产派遣已完成'


def observation_from_context(
    ctx: RunContext,
    results: Mapping[str, StepResult] | None = None,
) -> RewardObservation:
    """从 RunContext.observations 与各步结果 data 汇总观测数据。"""
    rew_obs = dict(ctx.observations.get('rewards', {}))
    est_obs = dict(ctx.observations.get('estate', {}))
    if results:
        rew_res = results.get('rewards')
        if rew_res is not None and isinstance(rew_res.data, Mapping):
            if 'activity' in rew_res.data and 'activity' not in rew_obs:
                rew_obs['activity'] = rew_res.data['activity']
                rew_obs['activity_checked'] = True
            if 'mail_red_dot' in rew_res.data and 'mail_red_dot' not in rew_obs:
                rew_obs['mail_red_dot'] = rew_res.data['mail_red_dot']
        est_res = results.get('estate')
        if est_res is not None and isinstance(est_res.data, Mapping):
            for k in ('estate_in_progress', 'assist_total', 'assist_finished', 'assist_redispatched'):
                if k in est_res.data and k not in est_obs:
                    est_obs[k] = est_res.data[k]

    return RewardObservation(
        activity=rew_obs.get('activity'),
        activity_checked=bool(rew_obs.get('activity_checked', 'activity' in rew_obs)),
        estate_in_progress=bool(est_obs.get('estate_in_progress', False)),
        assist_total=est_obs.get('assist_total'),
        assist_finished=est_obs.get('assist_finished'),
        assist_redispatched=est_obs.get('assist_redispatched'),
        mail_red_dot=rew_obs.get('mail_red_dot'),
    )


def _step_status_for(rec_status: RecordStatus) -> Status:
    return Status.PARTIAL if rec_status == RecordStatus.PARTIAL else Status.RETRY


def reconcile(
    progress: Progress,
    obs: RewardObservation,
    results: dict[str, StepResult] | None = None,
) -> list[str]:
    """按复核观测降级 progress（和可选 results）：只降级 done -> partial/retry，绝不升级。"""
    notices: list[str] = []

    if progress.status('rewards') == RecordStatus.DONE:
        if obs.activity_checked or obs.activity is not None:
            st, note = judge_rewards(obs.activity)
            if st != RecordStatus.DONE:
                if progress.downgrade('rewards', st, f'复核：{note}', data={'activity': obs.activity}):
                    notices.append(f'领取日常奖励 → {st.value}：{note}')
                    if results is not None and 'rewards' in results and results['rewards'].status == Status.OK:
                        old = results['rewards']
                        results['rewards'] = StepResult(
                            _step_status_for(st),
                            f'{old.message}（复核：{note}）' if old.message else f'复核：{note}',
                            data={**dict(old.data), 'activity': obs.activity},
                        )
        if obs.mail_red_dot is True and progress.status('rewards') == RecordStatus.DONE:
            note = '邮件仍有红点'
            if progress.downgrade('rewards', RecordStatus.RETRY, f'复核：{note}', data={'mail_red_dot': True}):
                notices.append(f'领取日常奖励 → retry：{note}')
                if results is not None and 'rewards' in results and results['rewards'].status == Status.OK:
                    old = results['rewards']
                    results['rewards'] = StepResult(
                        Status.RETRY,
                        f'{old.message}（复核：{note}）' if old.message else f'复核：{note}',
                        data={**dict(old.data), 'mail_red_dot': True},
                    )

    if progress.status('estate') == RecordStatus.DONE:
        if obs.estate_in_progress or obs.assist_total is not None or obs.assist_redispatched is False:
            st, note = judge_estate(
                obs.estate_in_progress,
                total=obs.assist_total,
                finished=obs.assist_finished,
                redispatched=obs.assist_redispatched,
            )
            if st != RecordStatus.DONE:
                if progress.downgrade('estate', st, f'复核：{note}', data={'estate_in_progress': obs.estate_in_progress}):
                    notices.append(f'房产派遣 → {st.value}：{note}')
                    if results is not None and 'estate' in results and results['estate'].status == Status.OK:
                        old = results['estate']
                        results['estate'] = StepResult(
                            _step_status_for(st),
                            f'{old.message}（复核：{note}）' if old.message else f'复核：{note}',
                            data={**dict(old.data), 'estate_in_progress': obs.estate_in_progress},
                        )

    return notices
