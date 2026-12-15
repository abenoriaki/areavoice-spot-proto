from __future__ import annotations

from typing import List, Optional

from app.schemas.interview import (
    InterviewPolicy,
    RespondentProfileInput,
    RewardSummary,
    SessionState,
    SessionWorkingMemory,
)
from app.services.planner_and_prompts import has_children


def is_target_school_district_family(
    profile: Optional[RespondentProfileInput],
    target_school_districts: Optional[List[str]] = None,
) -> bool:
    """物件が立つ場所の対象学区 × お子さまがいる世帯かどうかを判定する."""
    if not has_children(profile) or profile is None:
        return False

    targets = [t.strip() for t in (target_school_districts or []) if t.strip()]
    if not targets:
        return True

    chosen = (profile.school_district or "").strip()
    if not chosen:
        return False

    for t in targets:
        if chosen == t or chosen in t or t in chosen:
            return True
        # 「蒲田小学校・蒲田中学校区」に対して「蒲田小」等の部分一致も許容
        for token in t.replace("区", "").split("・"):
            tok = token.strip()
            if len(tok) >= 3 and tok in chosen:
                return True
    return False


def evaluate_transparent_reward(
    policy: InterviewPolicy,
    memory: SessionWorkingMemory,
    bonus_accepted: bool,
    session_state: SessionState,
    existing_reward: RewardSummary,
    profile: Optional[RespondentProfileInput] = None,
    target_school_districts: Optional[List[str]] = None,
) -> RewardSummary:
    """AIのブラックボックス採点を一切使わず、透明・決定論的な2段階ルール＋対象学区ファミリー個別招待を算出する."""
    is_finished = session_state in (
        SessionState.COMPLETED,
        SessionState.REWARD_CLAIMED,
        SessionState.INTAKE_SYNCED,
    )
    qualifies_followup_offer = (
        policy.followup_interview_enabled
        and is_target_school_district_family(profile, target_school_districts)
    )

    if memory.spot_survey_state is not None:
        sp = memory.spot_survey_state
        # テーマ単位のポイント（spot_eval_service.compute_earned_points と同じ計算）
        _covered = {e.topic_code for e in sp.entries if e.entry_kind in ("SPOT_EVAL", "ITEM_EVAL")}
        earned_pts = sum(int(t.theme_points or 0) for t in sp.themes if t.topic_code in _covered)
        req_pts = max(5, int(sp.min_complete_points or 15))
        target_pts = max(req_pts, int(sp.target_points or 18))
        total_chars = sum(len(e.comment_text or "") for e in sp.entries)
        meets_spot = earned_pts >= req_pts
        # 2か所目以降のスポット評価ボーナス（spot_eval_service.compute_bonus_points と同じ計算）
        _per_theme: dict = {}
        for _e in sp.entries:
            if _e.entry_kind == "SPOT_EVAL":
                _per_theme[_e.topic_code] = _per_theme.get(_e.topic_code, 0) + 1
        _max_theme = int(getattr(sp, "bonus_max_per_theme", 3) or 3)
        _max_total = int(getattr(sp, "bonus_max_points", 10) or 10)
        _yen_pt = int(getattr(sp, "bonus_yen_per_point", 50) or 50)
        bonus_pts = min(_max_total, sum(min(_max_theme, max(0, n - 1)) for n in _per_theme.values()))
        bonus_yen = bonus_pts * _yen_pt if meets_spot else 0
        spot_fields = {
            "bonus_stage_enabled": False,
            "required_substantive_turns": req_pts,
            "total_respondent_chars": total_chars,
            "required_chars_total": policy.min_substantive_chars_total,
            "meets_substance_threshold": meets_spot,
            "last_turn_short_warning": bool(memory.last_turn_short_warning),
            "followup_interview_incentive_yen": policy.followup_interview_incentive_yen,
            "followup_interview_duration_ja": policy.followup_interview_duration_ja,
            "followup_interview_formats": list(policy.followup_interview_formats),
            "followup_interview_description_ja": policy.followup_interview_description_ja,
            "followup_interview_opt_in": existing_reward.followup_interview_opt_in,
            "followup_preferred_format": existing_reward.followup_preferred_format,
        }
        if not is_finished:
            remain = max(0, req_pts - earned_pts)
            msg = (
                f"現在 {earned_pts} ポイント達成！（謝礼 {policy.base_reward_yen:,}円分の条件クリア済みです。目標 {target_pts} ポイントまで続けることも可能です）"
                if meets_spot
                else f"現在 {earned_pts} / 目標 {target_pts} ポイント（あと {remain} ポイント以上で謝礼 {policy.base_reward_yen:,}円分の達成ラインに到達します）"
            )
            return RewardSummary(
                eligible=False,
                reward_tier="NONE",
                base_amount_yen=policy.base_reward_yen,
                bonus_amount_yen=0,
                earned_amount_yen=0,
                substantive_turns=earned_pts,
                bonus_completed=False,
                transparent_reason_ja=msg,
                vault_claim_submitted=existing_reward.vault_claim_submitted,
                vault_receipt_id=existing_reward.vault_receipt_id,
                followup_interview_eligible=qualifies_followup_offer,
                **spot_fields,
            )
        if not meets_spot:
            return RewardSummary(
                eligible=False,
                reward_tier="NONE",
                base_amount_yen=policy.base_reward_yen,
                bonus_amount_yen=0,
                earned_amount_yen=0,
                substantive_turns=earned_pts,
                bonus_completed=False,
                transparent_reason_ja=(
                    f"謝礼進呈の基準（{req_pts} ポイント以上／今回の実績：{earned_pts} ポイント）に満たなかったため、今回は謝礼対象外となりました。"
                ),
                vault_claim_submitted=existing_reward.vault_claim_submitted,
                vault_receipt_id=existing_reward.vault_receipt_id,
                followup_interview_eligible=qualifies_followup_offer,
                **spot_fields,
            )
        return RewardSummary(
            eligible=True,
            reward_tier="BASE_COMPLETED",
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=bonus_yen,
            earned_amount_yen=policy.base_reward_yen + bonus_yen,
            substantive_turns=earned_pts,
            bonus_completed=bonus_yen > 0,
            transparent_reason_ja=(
                f"合計 {earned_pts} ポイントのスポット評価をいただき、謝礼 {policy.base_reward_yen:,}円分"
                + (f"＋ボーナス {bonus_yen:,}円分（合計 {policy.base_reward_yen + bonus_yen:,}円分）" if bonus_yen else "")
                + " が確定しました。"
            ),
            vault_claim_submitted=existing_reward.vault_claim_submitted,
            vault_receipt_id=existing_reward.vault_receipt_id,
            followup_interview_eligible=qualifies_followup_offer,
            **spot_fields,
        )

    core_covered = len(set(memory.covered_topics) | set(memory.skipped_topics)) >= 3
    meets_base_substance = (
        memory.SubstantiveTurnCount >= policy.min_substantive_turns_for_base
        and memory.total_respondent_chars >= policy.min_substantive_chars_total
    )

    common_followup_fields = {
        "bonus_stage_enabled": bool(policy.bonus_stage_enabled and policy.bonus_reward_yen > 0),
        "required_substantive_turns": policy.min_substantive_turns_for_base,
        "total_respondent_chars": memory.total_respondent_chars,
        "required_chars_total": policy.min_substantive_chars_total,
        "meets_substance_threshold": meets_base_substance,
        "last_turn_short_warning": bool(memory.last_turn_short_warning),
        "followup_interview_incentive_yen": policy.followup_interview_incentive_yen,
        "followup_interview_duration_ja": policy.followup_interview_duration_ja,
        "followup_interview_formats": list(policy.followup_interview_formats),
        "followup_interview_description_ja": policy.followup_interview_description_ja,
        "followup_interview_opt_in": existing_reward.followup_interview_opt_in,
        "followup_preferred_format": existing_reward.followup_preferred_format,
    }

    if memory.disqualified_out_of_area:
        return RewardSummary(
            eligible=False,
            reward_tier="NONE",
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=policy.bonus_reward_yen,
            earned_amount_yen=0,
            substantive_turns=memory.SubstantiveTurnCount,
            bonus_completed=False,
            transparent_reason_ja=(
                "対象エリアにお住まい・または普段ご利用されている実態が確認できなかったため、"
                "調査対象外としてインタビューを終了いたしました（謝礼進呈の対象外となります）。"
            ),
            vault_claim_submitted=existing_reward.vault_claim_submitted,
            vault_receipt_id=existing_reward.vault_receipt_id,
            followup_interview_eligible=False,
            **common_followup_fields,
        )

    if memory.disqualified_by_invalid:
        return RewardSummary(
            eligible=False,
            reward_tier="NONE",
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=policy.bonus_reward_yen,
            earned_amount_yen=0,
            substantive_turns=memory.SubstantiveTurnCount,
            bonus_completed=False,
            transparent_reason_ja=(
                "無音・意味の取れない入力や質問に沿わない不適切な入力が続いたため、"
                "規定によりインタビューを終了し、謝礼進呈の対象外となりました。"
            ),
            vault_claim_submitted=existing_reward.vault_claim_submitted,
            vault_receipt_id=existing_reward.vault_receipt_id,
            followup_interview_eligible=False,
            **common_followup_fields,
        )

    if not is_finished:
        extra_note = (
            f" また対象学区の子育て世帯の方には完了後に別途 {policy.followup_interview_incentive_yen:,}円分（{policy.followup_interview_duration_ja}）の対面・オンライン個別インタビュー案内もございます。"
            if qualifies_followup_offer
            else ""
        )
        if policy.bonus_stage_enabled and policy.bonus_reward_yen > 0:
            reason = (
                f"基本テーマ完了（有効回答 {policy.min_substantive_turns_for_base}回・{policy.min_substantive_chars_total}文字以上）で {policy.base_reward_yen:,}円、"
                f"ボーナス深掘り完了で +{policy.bonus_reward_yen:,}円（最大 {policy.base_reward_yen + policy.bonus_reward_yen:,}円）の対象になります。{extra_note}"
            )
        else:
            reason = (
                f"具体的な有効回答 {policy.min_substantive_turns_for_base}回以上・合計 {policy.min_substantive_chars_total}文字以上を満たして最後まで完了すると、"
                f"謝礼ギフト {policy.base_reward_yen:,}円分 の対象になります（「はい」「そこ」等の短い一言は有効回答に含まれません）。{extra_note}"
            )
        return RewardSummary(
            eligible=False,
            reward_tier="NONE",
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=policy.bonus_reward_yen,
            earned_amount_yen=0,
            substantive_turns=memory.SubstantiveTurnCount,
            bonus_completed=False,
            transparent_reason_ja=reason,
            vault_claim_submitted=existing_reward.vault_claim_submitted,
            vault_receipt_id=existing_reward.vault_receipt_id,
            followup_interview_eligible=qualifies_followup_offer,
            **common_followup_fields,
        )

    if not meets_base_substance or not core_covered:
        return RewardSummary(
            eligible=False,
            reward_tier="NONE",
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=policy.bonus_reward_yen,
            earned_amount_yen=0,
            substantive_turns=memory.SubstantiveTurnCount,
            bonus_completed=False,
            transparent_reason_ja=(
                f"謝礼進呈の基準（具体的な有効回答 {policy.min_substantive_turns_for_base}回以上・合計 {policy.min_substantive_chars_total}文字以上／"
                f"今回の実績：有効回答 {memory.SubstantiveTurnCount}回・{memory.total_respondent_chars}文字）"
                "に満たなかったため、今回は謝礼対象外となりました。"
            ),
            vault_claim_submitted=existing_reward.vault_claim_submitted,
            vault_receipt_id=existing_reward.vault_receipt_id,
            followup_interview_eligible=False,
            **common_followup_fields,
        )

    bonus_topics_done = (
        "VARIATION_GAP" in memory.covered_topics
        and "NEWCOMER_ADVICE" in memory.covered_topics
    )
    earned_bonus = (
        policy.bonus_stage_enabled
        and policy.bonus_reward_yen > 0
        and bonus_accepted
        and bonus_topics_done
        and memory.SubstantiveTurnCount >= (policy.min_substantive_turns_for_base + 2)
    )

    if earned_bonus:
        total = policy.base_reward_yen + policy.bonus_reward_yen
        return RewardSummary(
            eligible=True,
            reward_tier="BONUS_COMPLETED",
            base_amount_yen=policy.base_reward_yen,
            bonus_amount_yen=policy.bonus_reward_yen,
            earned_amount_yen=total,
            substantive_turns=memory.SubstantiveTurnCount,
            bonus_completed=True,
            transparent_reason_ja=(
                f"基本テーマ完了（{policy.base_reward_yen:,}円）＋ボーナス深掘り達成（+{policy.bonus_reward_yen:,}円）により、"
                f"合計 {total:,}円 の謝礼が確定しました。"
            ),
            vault_claim_submitted=existing_reward.vault_claim_submitted,
            vault_receipt_id=existing_reward.vault_receipt_id,
            followup_interview_eligible=qualifies_followup_offer,
            **common_followup_fields,
        )

    return RewardSummary(
        eligible=True,
        reward_tier="BASE_COMPLETED",
        base_amount_yen=policy.base_reward_yen,
        bonus_amount_yen=policy.bonus_reward_yen,
        earned_amount_yen=policy.base_reward_yen,
        substantive_turns=memory.SubstantiveTurnCount,
        bonus_completed=False,
        transparent_reason_ja=(
            f"基本テーマ完了基準を達成されたため、基本謝礼 {policy.base_reward_yen:,}円 が確定しました。"
        ),
        vault_claim_submitted=existing_reward.vault_claim_submitted,
        vault_receipt_id=existing_reward.vault_receipt_id,
        followup_interview_eligible=qualifies_followup_offer,
        **common_followup_fields,
    )
