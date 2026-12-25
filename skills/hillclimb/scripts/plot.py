#!/usr/bin/env python3
"""Generate a self-contained HTML+SVG progress plot for hillclimb runs."""
from __future__ import annotations

import argparse
import html as html_lib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple


PROVIDER_SVGS: Dict[str, str] = {
    'anthropic': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" '
        'fill-rule="evenodd" aria-hidden="true">'
        '<path d="M17.304 3.541h-3.672l6.696 16.918H24Zm-10.608 0L0 20.459h3.744'
        'l1.37-3.553h7.005l1.369 3.553h3.744L10.536 3.541Zm-.371 10.223L8.616 7.82'
        'l2.291 5.945Z"/>'
        '</svg>'
    ),
    'openai': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" '
        'aria-hidden="true">'
        '<path d="M22.2819 9.8211a5.9847 5.9847 0 0 0-.5157-4.9108 6.0462 6.0462 '
        '0 0 0-6.5098-2.9A6.0651 6.0651 0 0 0 4.9807 4.1818a5.9847 5.9847 0 0 '
        '0-3.9977 2.9 6.0462 6.0462 0 0 0 .7427 7.0966 5.98 5.98 0 0 0 .511 '
        '4.9107 6.051 6.051 0 0 0 6.5146 2.9001A5.9847 5.9847 0 0 0 13.2599 '
        '24a6.0557 6.0557 0 0 0 5.7718-4.2058 5.9894 5.9894 0 0 0 3.9977-2.9001 '
        '6.0557 6.0557 0 0 0-.7475-7.0729zm-9.022 12.6081a4.4755 4.4755 0 0 '
        '1-2.8764-1.0408l.1419-.0804 4.7783-2.7582a.7948.7948 0 0 0 '
        '.3927-.6813v-6.7369l2.02 1.1686a.071.071 0 0 1 .038.052v5.5826a4.504 '
        '4.504 0 0 1-4.4945 4.4944zm-9.6607-4.1254a4.4708 4.4708 0 0 '
        '1-.5346-3.0137l.142.0852 4.783 2.7582a.7712.7712 0 0 0 .7806 0l5.8428'
        '-3.3685v2.3324a.0804.0804 0 0 1-.0332.0615L9.74 19.9502a4.4992 4.4992 '
        '0 0 1-6.1408-1.6464zM2.3408 7.8956a4.485 4.485 0 0 1 '
        '2.3655-1.9728V11.6a.7664.7664 0 0 0 .3879.6765l5.8144 3.3543-2.0201 '
        '1.1685a.0757.0757 0 0 1-.071 0l-4.8303-2.7865A4.504 4.504 0 0 1 '
        '2.3408 7.872zm16.5963 3.8558L13.1038 8.364 15.1192 7.2a.0757.0757 0 0 '
        '1 .071 0l4.8303 2.7913a4.4944 4.4944 0 0 1-.6765 8.1042v-5.6772a.79 '
        '.79 0 0 0-.407-.667zm2.0107-3.0231l-.142-.0852-4.7735-2.7818a.7759 '
        '.7759 0 0 0-.7854 0L9.409 9.2297V6.8974a.0662.0662 0 0 1 '
        '.0284-.0615l4.8303-2.7866a4.4992 4.4992 0 0 1 6.6802 4.66zM8.3065 '
        '12.863l-2.02-1.1638a.0804.0804 0 0 1-.038-.0567V6.0742a4.4992 4.4992 '
        '0 0 1 7.3757-3.4537l-.142.0805L8.704 5.459a.7948.7948 0 0 0 '
        '.3927.6813zm1.0976-2.3654l2.602-1.4998 2.6069 1.4998v2.9994l-2.5974 '
        '1.4997-2.6067-1.4997Z"/>'
        '</svg>'
    ),
    'google': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" '
        'aria-hidden="true">'
        '<path d="M12 0.8C12 7.0 17.0 12 23.2 12C17.0 12 12 17.0 12 23.2'
        'C12 17.0 7.0 12 0.8 12C7.0 12 12 7.0 12 0.8Z"/>'
        '</svg>'
    ),
    'xai': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" '
        'aria-hidden="true">'
        '<path d="M3.5 4h3.6l5.2 6.9L17.4 4h3.1l-6.6 8.8L20.8 20h-3.6l-5.5-7.3'
        'L6.1 20H3l7-9.2L3.5 4Z"/>'
        '</svg>'
    ),
    'meta': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" '
        'stroke="currentColor" stroke-width="2.1" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true">'
        '<path d="M4.2 15.6C2.4 13.6 2.8 8.4 5.9 6.6c2.2-1.3 4.2.7 6.1 4.1'
        ' 1.9-3.4 3.9-5.4 6.1-4.1 3.1 1.8 3.5 7 1.7 9-1.7 1.9-4.2 1-6.4-2.5'
        'l-1.4-2.3-1.4 2.3c-2.2 3.5-4.7 4.4-6.4 2.5Z"/>'
        '</svg>'
    ),
    'mistral': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor" '
        'aria-hidden="true">'
        '<path d="M2 4h4v4H2zm16 0h4v4h-4zM2 8h8v4H2zm12 0h8v4h-8zM2 12h20v4H2z'
        'M2 16h4v4H2zm8 0h4v4h-4zm8 0h4v4h-4z"/>'
        '</svg>'
    ),
    'deepseek': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round" aria-hidden="true">'
        '<path d="M3 13c2.5-5 8-7 13-5.5 2.4.7 4.2 2.4 5 4.5-1.4 3.8-5.2 6.5-9.8 6.5'
        '-4 0-6.9-2-8.2-5.5Z"/>'
        '<circle cx="15.5" cy="11.5" r="1.2" fill="currentColor" stroke="none"/>'
        '</svg>'
    ),
    'generic': (
        '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" '
        'stroke="currentColor" stroke-width="2" aria-hidden="true">'
        '<circle cx="12" cy="12" r="7.5"/>'
        '<circle cx="12" cy="12" r="2.2" fill="currentColor"/>'
        '</svg>'
    ),
}

PROVIDER_ALIASES: Dict[str, str] = {
    'claude': 'anthropic',
    'anthropic': 'anthropic',
    'codex': 'openai',
    'openai': 'openai',
    'gemini': 'google',
    'google': 'google',
    'deepmind': 'google',
    'grok': 'xai',
    'xai': 'xai',
    'llama': 'meta',
    'meta': 'meta',
    'mistral': 'mistral',
    'deepseek': 'deepseek',
}


class PlotError(ValueError):
    pass


def _to_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or value is None:
        raise PlotError('invalid numeric value for {}: {!r}'.format(label, value))
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise PlotError('invalid numeric value for {}: {!r}'.format(label, value)) from None
    if not math.isfinite(num):
        raise PlotError('non-finite numeric value for {}: {!r}'.format(label, value))
    return num


def _decimals_of(value: float) -> int:
    text = '{:.12g}'.format(value).lower()
    if 'e' in text:
        mantissa, exp_str = text.split('e', 1)
        exp = int(exp_str)
        frac_len = len(mantissa.split('.', 1)[1]) if '.' in mantissa else 0
        return max(0, frac_len - exp)
    return len(text.split('.', 1)[1]) if '.' in text else 0


def _choose_scalar_decimals(values: List[float], target: Optional[float]) -> int:
    nums = list(values)
    if target is not None:
        nums.append(target)
    if not nums:
        return 1
    max_input_dec = max(_decimals_of(n) for n in nums)
    if max_input_dec <= 4:
        return max_input_dec
    sorted_nums = sorted(nums)
    pos_gaps = [sorted_nums[i] - sorted_nums[i - 1] for i in range(1, len(sorted_nums)) if sorted_nums[i] - sorted_nums[i - 1] > 1e-12]
    gap_dec = max(1, math.floor(-math.log10(min(pos_gaps))) + 2) if pos_gaps else 0
    non_zero = [abs(n) for n in nums if abs(n) > 1e-12]
    mag_dec = max(1, math.floor(-math.log10(min(non_zero))) + 2) if non_zero else 0
    target_dec = min(4, _decimals_of(target)) if target is not None else 0
    return max(1, min(6, max_input_dec, max(gap_dec, mag_dec, target_dec)))


def _optional_number(value: Any, label: str) -> Optional[float]:
    if value is None:
        return None
    return _to_number(value, label)


OPENAI_O_SERIES = re.compile(r'(?:^|[^a-z0-9])o[134](?:$|[^a-z0-9])')


def infer_provider(name: str, explicit: Optional[str] = None) -> str:
    if explicit:
        key = explicit.strip().lower()
        if key in PROVIDER_ALIASES:
            return PROVIDER_ALIASES[key]
    low = name.lower()
    if any(tok in low for tok in ('claude', 'opus', 'sonnet', 'haiku', 'anthropic')):
        return 'anthropic'
    if any(tok in low for tok in ('gpt', 'astra', 'codex', 'openai')) or OPENAI_O_SERIES.search(low):
        return 'openai'
    if any(tok in low for tok in ('gemini', 'neon', 'helium', 'carbon', 'google', 'deepmind')):
        return 'google'
    if any(tok in low for tok in ('grok', 'xai')):
        return 'xai'
    if any(tok in low for tok in ('llama', 'meta')):
        return 'meta'
    if 'mistral' in low or 'mixtral' in low:
        return 'mistral'
    if 'deepseek' in low:
        return 'deepseek'
    return 'generic'


def _normalize_score_entry(entry: Any, label: str) -> Any:
    if entry is None:
        return None
    if isinstance(entry, dict):
        out: Dict[str, float] = {}
        for k, v in entry.items():
            if v is not None:
                out[str(k)] = _to_number(v, '{}.{}'.format(label, k))
        return out if out else None
    return _to_number(entry, label)


def _normalize_score_map(raw_map: Any, members: List[Dict[str, str]], label: str) -> Optional[Dict[str, Any]]:
    if not isinstance(raw_map, dict):
        return None
    out: Dict[str, Any] = {}
    for member in members:
        mid = member['id']
        if mid in raw_map and raw_map[mid] is not None:
            val = _normalize_score_entry(raw_map[mid], '{}.{}'.format(label, mid))
            if val is not None:
                out[mid] = val
    return out if out else None


VALID_STATUSES: Dict[str, str] = {
    'baseline': 'Baseline',
    'kept': 'Kept',
    'reverted': 'Reverted',
    'inconclusive': 'Inconclusive',
    'recheck': 'Recheck',
}


def _normalize_status(raw_status: Any, label: str, allow_default_baseline: bool = False) -> str:
    if raw_status is None or (isinstance(raw_status, str) and not raw_status.strip()):
        if allow_default_baseline:
            return 'Baseline'
        raise PlotError(
            '{} requires "status" (one of: {})'.format(label, ', '.join(VALID_STATUSES.keys()))
        )
    key = str(raw_status).strip().lower()
    if key not in VALID_STATUSES:
        raise PlotError(
            'unsupported status {!r} for {}; expected one of: {}'.format(
                raw_status, label, ', '.join(VALID_STATUSES.keys())
            )
        )
    return VALID_STATUSES[key]


def _pick_explore_candidate(
    raw_scores: Dict[str, Any],
    same_as: Dict[str, Any],
    members: List[Dict[str, str]],
    references: List[str],
    vote: Dict[str, Any],
    label: str,
    chosen_winner: Optional[str],
) -> str:
    if chosen_winner:
        return str(chosen_winner)
    reserved = {'best', 'start'} | set(references)
    candidates = [str(c) for c in (vote.get('candidates') or []) if str(c)]
    if not candidates:
        cand_set: set[str] = set()
        for member in members:
            m_scores = raw_scores.get(member['id'])
            if isinstance(m_scores, dict):
                cand_set.update(m_scores.keys())
        cand_set.update(same_as.keys())
        candidates = sorted(cand_set - reserved)
    if not candidates:
        return 'best'
    best_cand: Optional[str] = None
    best_rank: Optional[Any] = None
    for cand in candidates:
        vals: List[float] = []
        for member in members:
            mid = member['id']
            m_scores = raw_scores.get(mid)
            if not isinstance(m_scores, dict):
                continue
            ck = cand if cand in m_scores else str(same_as.get(cand, cand))
            if ck in m_scores and m_scores[ck] is not None:
                val = _normalize_score_entry(m_scores[ck], '{}.{}.{}'.format(label, mid, cand))
                scalar = min(val.values()) if isinstance(val, dict) else val
                if scalar is not None:
                    vals.append(scalar)
        if not vals:
            continue
        rank = (len(vals), min(vals), sum(vals) / len(vals), cand)
        if best_rank is None or (rank[:3] > best_rank[:3]) or (rank[:3] == best_rank[:3] and cand < best_cand):
            best_rank = rank
            best_cand = cand
    return best_cand or 'best'


def _extract_vote_scores(
    vote: Dict[str, Any],
    members: List[Dict[str, str]],
    references: List[str],
    label: str,
    winner: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    scores, _ = _extract_vote_scores_with_target(vote, members, references, label, winner=winner)
    return scores


def _extract_vote_scores_with_target(
    vote: Dict[str, Any],
    members: List[Dict[str, str]],
    references: List[str],
    label: str,
    winner: Optional[str] = None,
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    raw_scores = vote.get('scores')
    if not isinstance(raw_scores, dict):
        return None, None
    same_as = vote.get('same_as') if isinstance(vote.get('same_as'), dict) else {}
    kind = vote.get('kind')
    chosen_winner = winner or vote.get('winner')
    explore_target: Optional[str] = None
    if kind == 'explore':
        explore_target = _pick_explore_candidate(
            raw_scores, same_as, members, references, vote, label, chosen_winner
        )
    out: Dict[str, Any] = {}
    for member in members:
        mid = member['id']
        m_scores = raw_scores.get(mid)
        if not isinstance(m_scores, dict):
            continue
        if kind == 'explore':
            target_key = explore_target or 'best'
        elif kind == 'target':
            target_key = 'best'
        else:
            target_key = 'new' if ('new' in m_scores or 'new' in same_as) else 'best'
        resolved_key = target_key if target_key in m_scores else str(same_as.get(target_key, target_key))
        if resolved_key in m_scores and m_scores[resolved_key] is not None:
            val = _normalize_score_entry(m_scores[resolved_key], '{}.{}.{}'.format(label, mid, target_key))
            if val is not None:
                out[mid] = val
    return (out if out else None), explore_target


def _normalize_ballot_history_rounds(raw: Dict[str, Any], members: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    rounds: List[Dict[str, Any]] = []
    references = [str(r) for r in (raw.get('references') or [])]
    baseline = raw.get('baseline')
    if isinstance(baseline, dict) and isinstance(baseline.get('scores'), dict):
        base_scores: Dict[str, Any] = {}
        for member in members:
            mid = member['id']
            m_scores = baseline['scores'].get(mid)
            if isinstance(m_scores, dict) and m_scores.get('start') is not None:
                val = _normalize_score_entry(m_scores['start'], 'baseline.{}.start'.format(mid))
                if val is not None:
                    base_scores[mid] = val
        if base_scores:
            rounds.append({
                'id': 'baseline',
                'label': 'Base',
                'full_label': 'Baseline',
                'status': 'Baseline',
                'note': str(baseline.get('note') or ''),
                'scores': base_scores,
            })

    for idx, rnd in enumerate(raw.get('rounds') or []):
        if not isinstance(rnd, dict):
            raise PlotError('round {} must be a JSON object'.format(idx + 1))
        rnum = rnd.get('round', idx + 1)
        label = str(rnd.get('label') or 'R{}'.format(rnum))
        full_label = str(rnd.get('full_label') or rnd.get('label') or 'Round {}'.format(rnum))
        votes = rnd.get('votes') if isinstance(rnd.get('votes'), list) else []
        winner = rnd.get('winner')

        primary_scores: Optional[Dict[str, Any]] = None
        confirm_scores: Optional[Dict[str, Any]] = None
        repeat_scores: Optional[Dict[str, Any]] = None

        if votes:
            trim_votes = [v for v in votes if isinstance(v, dict) and v.get('kind') == 'trim']
            if trim_votes:
                trim_idx = votes.index(trim_votes[-1])
                primary_scores, chosen = _extract_vote_scores_with_target(trim_votes[-1], members, references, 'round{}.trim'.format(rnum), winner=winner)
                round_winner = winner or chosen
                after_trim = [v for v in votes[trim_idx + 1:] if isinstance(v, dict)]
                if after_trim:
                    confirm_scores = _extract_vote_scores(after_trim[0], members, references, 'round{}.confirm'.format(rnum), winner=round_winner)
            else:
                dict_votes = [v for v in votes if isinstance(v, dict)]
                round_winner = winner
                if dict_votes:
                    primary_scores, chosen = _extract_vote_scores_with_target(dict_votes[0], members, references, 'round{}.primary'.format(rnum), winner=round_winner)
                    round_winner = round_winner or chosen
                if len(dict_votes) >= 2:
                    confirm_scores = _extract_vote_scores(dict_votes[1], members, references, 'round{}.confirm'.format(rnum), winner=round_winner)
                if len(dict_votes) >= 3:
                    repeat_scores = _extract_vote_scores(dict_votes[2], members, references, 'round{}.repeat'.format(rnum), winner=round_winner)

        if primary_scores is None and isinstance(rnd.get('scores'), dict):
            primary_scores = _normalize_score_map(rnd['scores'], members, 'round{}.scores'.format(rnum))

        note = str(rnd.get('note') or '')
        if not note:
            parts: List[str] = []
            targeted = rnd.get('targeted')
            if isinstance(targeted, list) and targeted:
                parts.append(', '.join(str(t) for t in targeted))
            if rnd.get('trimmed_part'):
                parts.append('trimmed {}'.format(rnd['trimmed_part']))
            note = '; '.join(parts)

        raw_status = rnd.get('status') if 'status' in rnd else rnd.get('decision')
        status = _normalize_status(raw_status, 'round {}'.format(rnum))
        entry: Dict[str, Any] = {
            'id': str(rnd.get('id') or 'r{}'.format(rnum)),
            'label': label,
            'full_label': full_label,
            'status': status,
            'note': note,
            'scores': primary_scores or {},
        }
        if confirm_scores:
            entry['confirm'] = confirm_scores
        if repeat_scores:
            entry['repeat'] = repeat_scores
        rounds.append(entry)
    return rounds


def normalize_payload(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise PlotError('input JSON must be an object')

    mode = raw.get('mode')
    if mode is None:
        mode = 'council' if raw.get('members') else 'scalar'
    if mode not in ('council', 'scalar'):
        raise PlotError('unsupported mode: {!r}'.format(mode))

    target = _optional_number(raw.get('target'), 'target')

    if mode == 'council':
        members_in = raw.get('members')
        if not isinstance(members_in, list) or not members_in:
            raise PlotError('council mode requires non-empty "members"')
        member_meta = raw.get('member_meta') if isinstance(raw.get('member_meta'), dict) else {}
        members: List[Dict[str, str]] = []
        seen_ids: set[str] = set()
        for idx, item in enumerate(members_in):
            if isinstance(item, str):
                mid = item.strip()
                meta = member_meta.get(mid) if isinstance(member_meta.get(mid), dict) else {}
                model = str(meta.get('model') or mid)
                effort = str(meta.get('effort') or '')
                provider = infer_provider(model + ' ' + mid, meta.get('provider'))
            elif isinstance(item, dict):
                mid = str(item.get('id') or item.get('model') or 'm{}'.format(idx + 1)).strip()
                model = str(item.get('model') or mid)
                effort = str(item.get('effort') or '')
                provider = infer_provider(model + ' ' + mid, item.get('provider'))
            else:
                raise PlotError('member {} must be a string or object'.format(idx + 1))
            if not mid or mid in seen_ids:
                raise PlotError('invalid or duplicate member id: {!r}'.format(mid))
            seen_ids.add(mid)
            members.append({
                'id': mid,
                'model': model,
                'effort': effort,
                'provider': provider,
            })

        is_ballot_history = isinstance(raw.get('baseline'), dict) or any(
            isinstance(r, dict) and isinstance(r.get('votes'), list)
            for r in (raw.get('rounds') or [])
        )
        if is_ballot_history:
            rounds = _normalize_ballot_history_rounds(raw, members)
        else:
            raw_rounds = raw.get('rounds')
            if not isinstance(raw_rounds, list) or not raw_rounds:
                raise PlotError('council mode requires non-empty "rounds"')
            rounds = []
            for idx, r in enumerate(raw_rounds):
                if not isinstance(r, dict):
                    raise PlotError('round {} must be a JSON object'.format(idx + 1))
                scores = _normalize_score_map(r.get('scores'), members, 'rounds[{}].scores'.format(idx)) or {}
                raw_status = r.get('status') if 'status' in r else r.get('decision')
                status = _normalize_status(raw_status, 'rounds[{}]'.format(idx), allow_default_baseline=(idx == 0))
                entry: Dict[str, Any] = {
                    'id': str(r.get('id') or 'r{}'.format(idx)),
                    'label': str(r.get('label') or ('Base' if idx == 0 else 'R{}'.format(idx))),
                    'full_label': str(r.get('full_label') or r.get('label') or ('Baseline' if idx == 0 else 'Round {}'.format(idx))),
                    'status': status,
                    'note': str(r.get('note') or ''),
                    'scores': scores,
                }
                confirm = _normalize_score_map(r.get('confirm'), members, 'rounds[{}].confirm'.format(idx))
                if confirm:
                    entry['confirm'] = confirm
                repeat = _normalize_score_map(r.get('repeat'), members, 'rounds[{}].repeat'.format(idx))
                if repeat:
                    entry['repeat'] = repeat
                rounds.append(entry)

        if not rounds:
            raise PlotError('council mode requires at least one round or baseline')

        dimensions = [str(d) for d in (raw.get('dimensions') or [])]
        if not dimensions:
            for r in rounds:
                for val in (r.get('scores') or {}).values():
                    if isinstance(val, dict):
                        dimensions = list(val.keys())
                        break
                if dimensions:
                    break

        agg = str(raw.get('dimension_aggregate') or 'min').lower()
        if agg not in ('min', 'mean'):
            raise PlotError('dimension_aggregate must be "min" or "mean": {!r}'.format(agg))

        return {
            'mode': 'council',
            'title': str(raw.get('title') or 'Council scores by round'),
            'target': target,
            'dimensions': dimensions,
            'dimension_aggregate': agg,
            'members': members,
            'rounds': rounds,
        }

    raw_rounds = raw.get('rounds')
    if not isinstance(raw_rounds, list) or not raw_rounds:
        raise PlotError('scalar mode requires non-empty "rounds"')
    direction = str(raw.get('direction') or 'higher').lower()
    if direction not in ('higher', 'lower'):
        raise PlotError('direction must be "higher" or "lower": {!r}'.format(direction))

    scalar_rounds: List[Dict[str, Any]] = []
    for idx, r in enumerate(raw_rounds):
        if not isinstance(r, dict):
            raise PlotError('round {} must be a JSON object'.format(idx + 1))
        val_raw = r.get('value') if 'value' in r else r.get('score')
        val = _optional_number(val_raw, 'rounds[{}].value'.format(idx))
        raw_status = r.get('status') if 'status' in r else r.get('decision')
        status = _normalize_status(raw_status, 'rounds[{}]'.format(idx), allow_default_baseline=(idx == 0))
        scalar_rounds.append({
            'id': str(r.get('id') or 'r{}'.format(idx)),
            'label': str(r.get('label') or ('Base' if idx == 0 else 'R{}'.format(idx))),
            'full_label': str(r.get('full_label') or r.get('label') or ('Baseline' if idx == 0 else 'Round {}'.format(idx))),
            'status': status,
            'note': str(r.get('note') or ''),
            'value': val,
        })

    scalar_values = [r['value'] for r in scalar_rounds if r['value'] is not None]
    return {
        'mode': 'scalar',
        'title': str(raw.get('title') or '{} by round'.format(raw.get('metric') or 'Metric')),
        'metric': str(raw.get('metric') or 'Metric'),
        'unit': str(raw.get('unit') or ''),
        'direction': direction,
        'target': target,
        'decimals': _choose_scalar_decimals(scalar_values, target),
        'rounds': scalar_rounds,
    }


def _safe_json_for_script(obj: Any) -> str:
    return (
        json.dumps(obj, separators=(',', ':'))
        .replace('&', '\\u0026')
        .replace('<', '\\u003c')
        .replace('>', '\\u003e')
    )


def render_html(data: Dict[str, Any]) -> str:
    payload = normalize_payload(data)
    title_escaped = html_lib.escape(payload['title'])
    payload_json = _safe_json_for_script(payload)
    logos_json = _safe_json_for_script(PROVIDER_SVGS)

    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title_escaped}</title>
<style>
:root {{
  color-scheme: light dark;
}}
#hc-plot {{
  --c-1: var(--chart-1, #2563eb);
  --c-2: var(--chart-2, #0d9488);
  --c-3: var(--chart-3, #d97706);
  --c-4: var(--chart-4, #7c3aed);
  --c-5: var(--chart-5, #db2777);
  --c-6: var(--chart-6, #0891b2);
  --ink: var(--foreground, CanvasText);
  --bg: var(--background, Canvas);
  --muted-ink: color-mix(in srgb, var(--ink) 62%, var(--bg));
  --faint-ink: color-mix(in srgb, var(--ink) 44%, var(--bg));
  --line: var(--border, color-mix(in srgb, var(--ink) 14%, transparent));
  --surf: var(--secondary, color-mix(in srgb, var(--ink) 6%, transparent));
  --pill-bg: color-mix(in srgb, var(--ink) 7%, transparent);
  --ok: var(--success, #16a34a);
  --bad: var(--destructive, #dc2626);
  color: var(--ink);
  font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
  font-size: 13px;
  line-height: 1.4;
  font-variant-numeric: tabular-nums;
}}
#hc-plot * {{ box-sizing: border-box; }}
#hc-plot .top {{
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px 14px;
  margin-bottom: 10px;
}}
#hc-plot .title-wrap {{ min-width: 0; }}
#hc-plot h2 {{
  margin: 0;
  font-size: 15px;
  font-weight: 600;
  letter-spacing: -0.015em;
  line-height: 1.3;
}}
#hc-plot .subtitle {{
  margin-top: 2px;
  font-size: 12px;
  color: var(--muted-ink);
}}
#hc-plot .controls {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}}
#hc-plot .seg {{
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: 8px;
  background: var(--surf);
}}
#hc-plot .seg button {{
  appearance: none;
  border: 0;
  background: transparent;
  color: var(--muted-ink);
  font: inherit;
  font-size: 12px;
  font-weight: 500;
  padding: 4px 9px;
  border-radius: 6px;
  cursor: pointer;
  white-space: nowrap;
}}
#hc-plot .seg button:hover {{ color: var(--ink); }}
#hc-plot .seg button[aria-pressed="true"] {{
  background: var(--bg);
  color: var(--ink);
  font-weight: 600;
  box-shadow: 0 1px 2px color-mix(in srgb, var(--ink) 12%, transparent);
}}
#hc-plot .legend {{
  display: flex;
  flex-wrap: wrap;
  gap: 6px 8px;
  margin: 0 0 8px;
}}
#hc-plot .chip {{
  appearance: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 9px 5px 8px;
  border-radius: var(--radius, 8px);
  border: 1px solid var(--line);
  background: transparent;
  color: var(--ink);
  font: inherit;
  font-size: 12.5px;
  cursor: pointer;
  transition: opacity 0.14s ease, border-color 0.14s ease, background-color 0.14s ease;
}}
#hc-plot .chip:hover {{
  background: color-mix(in srgb, var(--series-color) 7%, transparent);
  border-color: color-mix(in srgb, var(--series-color) 45%, var(--line));
}}
#hc-plot .chip.is-solo {{
  background: color-mix(in srgb, var(--series-color) 11%, transparent);
  border-color: var(--series-color);
}}
#hc-plot .chip.is-dim {{
  opacity: 0.36;
}}
#hc-plot .swatch {{
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
}}
#hc-plot .logo {{
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 14px;
  height: 14px;
  color: var(--series-color);
  flex-shrink: 0;
}}
#hc-plot .model-name {{
  font-weight: 500;
  white-space: nowrap;
}}
#hc-plot .effort {{
  font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace);
  font-size: 10.5px;
  line-height: 1;
  padding: 2.5px 5px;
  border-radius: 4px;
  background: var(--pill-bg);
  color: var(--muted-ink);
  letter-spacing: 0.01em;
}}
#hc-plot .chip-val {{
  font-weight: 600;
  font-size: 12px;
  margin-left: 2px;
  color: var(--ink);
}}
#hc-plot .chart-wrap {{
  position: relative;
  width: 100%;
}}
#hc-plot svg.chart {{
  display: block;
  width: 100%;
  height: 284px;
  overflow: visible;
  touch-action: pan-y;
  user-select: none;
}}
#hc-plot .axis-tick {{
  fill: var(--muted-ink);
  font-size: 11px;
}}
#hc-plot .axis-tick.active {{
  fill: var(--ink);
  font-weight: 600;
}}
#hc-plot .rev-x {{
  fill: var(--faint-ink);
  font-size: 10.5px;
  font-weight: 600;
}}
#hc-plot .target-lbl {{
  fill: var(--muted-ink);
  font-size: 11px;
  font-weight: 600;
}}
#hc-plot .meta-bar {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 12px;
  margin-top: 2px;
  padding-bottom: 10px;
  font-size: 11.5px;
  color: var(--muted-ink);
}}
#hc-plot .keys {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 14px;
}}
#hc-plot .key-item {{
  display: inline-flex;
  align-items: center;
  gap: 5px;
}}
#hc-plot .dot-kept {{
  width: 7px;
  height: 7px;
  border-radius: 99px;
  background: var(--muted-ink);
}}
#hc-plot .dot-rev {{
  width: 7px;
  height: 7px;
  border-radius: 99px;
  border: 1.7px solid var(--muted-ink);
  background: var(--bg);
}}
#hc-plot .dash-key {{
  width: 14px;
  border-top: 1.5px dashed var(--muted-ink);
}}
#hc-plot .whisker-key {{
  width: 2px;
  height: 10px;
  border-radius: 1px;
  background: var(--faint-ink);
}}
#hc-plot .zoom-toggle {{
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
  color: var(--muted-ink);
  white-space: nowrap;
}}
#hc-plot .zoom-toggle input {{
  margin: 0;
  accent-color: var(--ink);
}}
#hc-plot .inspector {{
  border-top: 1px solid var(--line);
  padding-top: 10px;
}}
#hc-plot .insp-head {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 6px 12px;
  margin-bottom: 6px;
}}
#hc-plot .insp-left {{
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  min-width: 0;
}}
#hc-plot select.round-sel {{
  font: inherit;
  font-size: 12.5px;
  font-weight: 600;
  color: var(--ink);
  background: var(--bg);
  border: 1px solid var(--line);
  border-radius: 6px;
  padding: 3px 8px;
  cursor: pointer;
}}
#hc-plot .badge {{
  font-size: 11px;
  font-weight: 600;
  padding: 2px 7px;
  border-radius: 99px;
  background: var(--pill-bg);
  color: var(--muted-ink);
}}
#hc-plot .badge.kept {{
  background: color-mix(in srgb, var(--ok) 14%, transparent);
  color: var(--ok);
}}
#hc-plot .badge.reverted {{
  background: color-mix(in srgb, var(--bad) 12%, transparent);
  color: var(--bad);
}}
#hc-plot .insp-note {{
  font-size: 12px;
  color: var(--muted-ink);
  margin: 0 0 8px;
}}
#hc-plot .insp-summary {{
  font-size: 12px;
  color: var(--muted-ink);
}}
#hc-plot .table-scroll {{
  overflow-x: auto;
}}
#hc-plot table {{
  width: 100%;
  border-collapse: collapse;
  font-size: 12.5px;
}}
#hc-plot th, #hc-plot td {{
  padding: 5px 6px;
  text-align: right;
  border-bottom: 1px solid color-mix(in srgb, var(--line) 65%, transparent);
  white-space: nowrap;
}}
#hc-plot tr:last-child td {{ border-bottom: 0; }}
#hc-plot th {{
  font-size: 11.5px;
  font-weight: 500;
  color: var(--muted-ink);
  padding-top: 2px;
}}
#hc-plot th:first-child, #hc-plot td:first-child {{
  text-align: left;
  padding-left: 0;
}}
#hc-plot th:last-child, #hc-plot td:last-child {{
  padding-right: 0;
}}
#hc-plot .tbl-model {{
  display: inline-flex;
  align-items: center;
  gap: 6px;
}}
#hc-plot .tbl-model .logo {{ width: 13px; height: 13px; }}
#hc-plot .tbl-model .effort {{ font-size: 10px; }}
#hc-plot .delta-pos {{ color: var(--ok); font-weight: 500; }}
#hc-plot .delta-neg {{ color: var(--bad); font-weight: 500; }}
#hc-plot .delta-flat {{ color: var(--muted-ink); }}
#hc-plot .score-strong {{ font-weight: 600; }}
@media (max-width: 480px) {{
  #hc-plot .chip {{
    padding: 4px 7px;
    font-size: 12px;
    gap: 5px;
  }}
  #hc-plot svg.chart {{ height: 254px; }}
  #hc-plot th, #hc-plot td {{ font-size: 12px; padding: 4px 5px; }}
}}
</style>
</head>
<body>
<div id="hc-plot">
  <div class="top">
    <div class="title-wrap">
      <h2 id="hc-title"></h2>
      <div class="subtitle" id="hc-sub"></div>
    </div>
    <div class="controls" id="hc-controls"></div>
  </div>
  <div class="legend" id="hc-legend" role="group" aria-label="Series"></div>
  <div class="chart-wrap">
    <svg class="chart" id="hc-svg" role="img" tabindex="0"></svg>
  </div>
  <div class="meta-bar">
    <div class="keys" id="hc-keys"></div>
    <label class="zoom-toggle" id="hc-zoom-wrap">
      <input type="checkbox" id="hc-zoom">
      <span>Zoom plateau</span>
    </label>
  </div>
  <div class="inspector">
    <div class="insp-head">
      <div class="insp-left">
        <select class="round-sel" id="hc-round-sel" aria-label="Inspect round"></select>
        <span class="badge" id="hc-status"></span>
      </div>
      <div class="insp-summary" id="hc-summary"></div>
    </div>
    <div class="insp-note" id="hc-note"></div>
    <div class="table-scroll">
      <table aria-live="polite">
        <thead id="hc-thead"></thead>
        <tbody id="hc-tbody"></tbody>
      </table>
    </div>
  </div>
</div>
<script>
(() => {{
  const DATA = {payload_json};
  const LOGOS = {logos_json};
  const COLORS = ['var(--c-1)', 'var(--c-2)', 'var(--c-3)', 'var(--c-4)', 'var(--c-5)', 'var(--c-6)'];
  const SHAPES = ['circle', 'square', 'diamond', 'triangle', 'circle', 'square'];

  const titleEl = document.getElementById('hc-title');
  const subEl = document.getElementById('hc-sub');
  const controlsEl = document.getElementById('hc-controls');
  const legendEl = document.getElementById('hc-legend');
  const svg = document.getElementById('hc-svg');
  const keysEl = document.getElementById('hc-keys');
  const zoomWrap = document.getElementById('hc-zoom-wrap');
  const zoomEl = document.getElementById('hc-zoom');
  const selEl = document.getElementById('hc-round-sel');
  const statusEl = document.getElementById('hc-status');
  const summaryEl = document.getElementById('hc-summary');
  const noteEl = document.getElementById('hc-note');
  const theadEl = document.getElementById('hc-thead');
  const tbodyEl = document.getElementById('hc-tbody');

  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  const isCouncil = DATA.mode === 'council';
  const rounds = DATA.rounds || [];
  const members = isCouncil
    ? (DATA.members || [])
    : [{{ id: 'metric', model: DATA.metric || 'Metric', effort: '', provider: 'generic' }}];
  const dims = isCouncil ? (DATA.dimensions || []) : [];
  const hasSpread = isCouncil && rounds.some(r => r.confirm || r.repeat);
  const lowerIsBetter = !isCouncil && DATA.direction === 'lower';

  let dimMode = dims.length ? 'agg' : 'raw';
  let soloId = null;
  let selectedIdx = Math.max(0, rounds.length - 1);

  const scalarDecimals = isCouncil ? 1 : (DATA.decimals != null ? Number(DATA.decimals) : 1);

  function fmtVal(n, withUnit = false) {{
    if (n == null) return '—';
    const txt = Number(n).toFixed(scalarDecimals);
    return withUnit && !isCouncil && DATA.unit ? `${{txt}} ${{DATA.unit}}` : txt;
  }}

  const statusKind = (s) => {{
    const k = String(s || '').toLowerCase();
    if (k.includes('revert') || k.includes('reject')) return 'reverted';
    if (k.includes('base') || k.includes('start')) return 'baseline';
    if (k.includes('recheck')) return 'recheck';
    if (k.includes('inconclusive')) return 'inconclusive';
    return 'kept';
  }};

  const isKeptOnFrontier = (r) => {{
    const k = statusKind(r.status);
    return k === 'baseline' || k === 'kept' || k === 'recheck';
  }};

  function extractScore(entry) {{
    if (entry == null) return null;
    if (typeof entry === 'number') return entry;
    if (typeof entry === 'object') {{
      if (dimMode !== 'agg' && dimMode !== 'raw' && entry[dimMode] != null) return Number(entry[dimMode]);
      const vals = dims.length
        ? dims.map(d => entry[d]).filter(v => v != null).map(Number)
        : Object.values(entry).filter(v => v != null).map(Number);
      if (!vals.length) return null;
      return DATA.dimension_aggregate === 'mean'
        ? vals.reduce((a, b) => a + b, 0) / vals.length
        : Math.min(...vals);
    }}
    return null;
  }}

  function roundValue(r, mid) {{
    if (!isCouncil) return r.value != null ? Number(r.value) : null;
    return extractScore(r.scores && r.scores[mid]);
  }}

  function roundSpreadValues(r, mid) {{
    if (!isCouncil) return [];
    const out = [];
    const p = extractScore(r.scores && r.scores[mid]);
    if (p != null) out.push(p);
    for (const key of ['confirm', 'repeat']) {{
      const v = extractScore(r[key] && r[key][mid]);
      if (v != null) out.push(v);
    }}
    return out;
  }}

  function markerSvg(shape, x, y, r, color, filled) {{
    const fill = filled ? color : 'var(--bg)';
    const sw = filled ? 1.2 : 2;
    if (shape === 'square') {{
      const s = r * 1.75;
      return `<rect x="${{(x - s / 2).toFixed(1)}}" y="${{(y - s / 2).toFixed(1)}}" width="${{s.toFixed(1)}}" height="${{s.toFixed(1)}}" rx="1.4" fill="${{fill}}" stroke="${{color}}" stroke-width="${{sw}}"/>`;
    }}
    if (shape === 'diamond') {{
      const d = r * 1.32;
      const pts = `${{x.toFixed(1)}},${{(y - d).toFixed(1)}} ${{(x + d).toFixed(1)}},${{y.toFixed(1)}} ${{x.toFixed(1)}},${{(y + d).toFixed(1)}} ${{(x - d).toFixed(1)}},${{y.toFixed(1)}}`;
      return `<polygon points="${{pts}}" fill="${{fill}}" stroke="${{color}}" stroke-width="${{sw}}"/>`;
    }}
    if (shape === 'triangle') {{
      const h = r * 1.35;
      const w = r * 1.35;
      const pts = `${{x.toFixed(1)}},${{(y - h).toFixed(1)}} ${{(x + w).toFixed(1)}},${{(y + h * 0.85).toFixed(1)}} ${{(x - w).toFixed(1)}},${{(y + h * 0.85).toFixed(1)}}`;
      return `<polygon points="${{pts}}" fill="${{fill}}" stroke="${{color}}" stroke-width="${{sw}}" stroke-linejoin="round"/>`;
    }}
    return `<circle cx="${{x.toFixed(1)}}" cy="${{y.toFixed(1)}}" r="${{r.toFixed(1)}}" fill="${{fill}}" stroke="${{color}}" stroke-width="${{sw}}"/>`;
  }}

  function swatchSvg(shape, color) {{
    return `<svg viewBox="0 0 22 12" width="22" height="12" aria-hidden="true">`
      + `<line x1="1" y1="6" x2="21" y2="6" stroke="${{color}}" stroke-width="2" stroke-linecap="round"/>`
      + markerSvg(shape, 11, 6, 3.2, color, true)
      + `</svg>`;
  }}

  function buildControls() {{
    controlsEl.innerHTML = '';
    if (dims.length) {{
      const g = document.createElement('div');
      g.className = 'seg';
      g.setAttribute('role', 'group');
      g.setAttribute('aria-label', 'Score dimension');
      const opts = [
        {{ key: 'agg', label: DATA.dimension_aggregate === 'mean' ? 'Mean' : 'Min (' + dims.join('/') + ')' }},
        ...dims.map(d => ({{ key: d, label: d }})),
      ];
      opts.forEach(opt => {{
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = opt.label;
        btn.setAttribute('aria-pressed', String(dimMode === opt.key));
        btn.addEventListener('click', () => {{
          dimMode = opt.key;
          renderAll();
        }});
        g.appendChild(btn);
      }});
      controlsEl.appendChild(g);
    }}
  }}

  function buildHeader() {{
    titleEl.textContent = DATA.title;
    const kept = rounds.filter(r => statusKind(r.status) === 'kept').length;
    const rev = rounds.filter(r => statusKind(r.status) === 'reverted').length;
    const inc = rounds.filter(r => statusKind(r.status) === 'inconclusive').length;
    const totalAttempts = kept + rev + inc;
    const bits = [];
    if (totalAttempts) {{
      const breakdown = [`${{kept}} kept`, `${{rev}} reverted`];
      if (inc) breakdown.push(`${{inc}} inconclusive`);
      bits.push(`${{totalAttempts}} rounds (${{breakdown.join(', ')}})`);
    }}
    if (DATA.target != null) {{
      const dirArrow = !isCouncil ? (lowerIsBetter ? '≤ ' : '≥ ') : '';
      bits.push(`Target ${{dirArrow}}${{fmtVal(DATA.target, true)}}`);
    }}
    subEl.textContent = bits.join(' · ');
  }}

  function buildLegend() {{
    legendEl.innerHTML = '';
    if (!isCouncil) {{
      legendEl.style.display = 'none';
      return;
    }}
    legendEl.style.display = '';
    const r = rounds[selectedIdx];
    members.forEach((m, idx) => {{
      const color = COLORS[idx % COLORS.length];
      const shape = SHAPES[idx % SHAPES.length];
      const val = r ? roundValue(r, m.id) : null;
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'chip' + (soloId === m.id ? ' is-solo' : (soloId ? ' is-dim' : ''));
      chip.style.setProperty('--series-color', color);
      chip.setAttribute('aria-pressed', String(soloId === m.id));
      chip.title = soloId === m.id ? 'Click to show all models' : 'Click to highlight ' + m.model;

      const logoMarkup = LOGOS[m.provider] || LOGOS.generic;
      const effortMarkup = m.effort ? `<span class="effort">${{esc(m.effort)}}</span>` : '';
      const valMarkup = val != null ? `<span class="chip-val">${{fmtVal(val)}}</span>` : '';
      chip.innerHTML =
        `<span class="swatch">${{swatchSvg(shape, color)}}</span>`
        + `<span class="logo">${{logoMarkup}}</span>`
        + `<span class="model-name">${{esc(m.model)}}</span>`
        + effortMarkup
        + valMarkup;

      chip.addEventListener('click', () => {{
        soloId = soloId === m.id ? null : m.id;
        renderAll();
      }});
      legendEl.appendChild(chip);
    }});
  }}

  function buildKeys() {{
    const items = [
      '<span class="key-item"><i class="dot-kept"></i>Kept frontier</span>',
      '<span class="key-item"><i class="dot-rev"></i>Reverted attempt</span>',
    ];
    if (hasSpread) {{
      items.push('<span class="key-item"><i class="whisker-key"></i>Repeat spread</span>');
    }}
    if (DATA.target != null) {{
      items.push(`<span class="key-item"><i class="dash-key"></i>Target (${{esc(fmtVal(DATA.target, true))}})</span>`);
    }}
    keysEl.innerHTML = items.join('');
    zoomWrap.style.display = rounds.length >= 4 ? '' : 'none';
  }}

  function populateSelect() {{
    if (selEl.options.length === rounds.length) {{
      selEl.value = String(selectedIdx);
      return;
    }}
    selEl.innerHTML = '';
    rounds.forEach((r, i) => {{
      const opt = document.createElement('option');
      opt.value = String(i);
      opt.textContent = r.full_label || r.label || ('Round ' + i);
      selEl.appendChild(opt);
    }});
    selEl.value = String(selectedIdx);
  }}

  function previousKeptIndex(idx) {{
    for (let i = idx - 1; i >= 0; i--) {{
      if (isKeptOnFrontier(rounds[i])) return i;
    }}
    return -1;
  }}

  function renderInspector() {{
    const r = rounds[selectedIdx];
    if (!r) return;
    selEl.value = String(selectedIdx);
    const kind = statusKind(r.status);
    const roundTitle = r.full_label || r.label || '';
    const showBadge = Boolean(r.status) && r.status.toLowerCase() !== roundTitle.toLowerCase();
    statusEl.textContent = r.status || '';
    statusEl.className = 'badge' + (kind === 'kept' ? ' kept' : kind === 'reverted' ? ' reverted' : '');
    statusEl.style.display = showBadge ? '' : 'none';
    noteEl.textContent = r.note || '';
    noteEl.style.display = r.note ? '' : 'none';

    const vals = members.map(m => roundValue(r, m.id)).filter(v => v != null);
    if (vals.length) {{
      const mn = Math.min(...vals);
      const avg = vals.reduce((a, b) => a + b, 0) / vals.length;
      summaryEl.textContent = isCouncil
        ? `Low ${{mn.toFixed(1)}} · Mean ${{avg.toFixed(2)}}`
        : fmtVal(vals[0], true);
    }} else {{
      summaryEl.textContent = '';
    }}

    const prevIdx = previousKeptIndex(selectedIdx);
    const showConfirm = isCouncil && Boolean(r.confirm);
    const showRepeat = isCouncil && Boolean(r.repeat);

    const cols = [
      isCouncil ? 'Model' : 'Metric',
      dims.length && dimMode === 'agg' ? dims.join(' / ') : (isCouncil ? 'Primary' : 'Value'),
    ];
    if (showConfirm) cols.push('Confirm');
    if (showRepeat) cols.push('Repeat');
    if (prevIdx >= 0) cols.push('vs prev kept');

    theadEl.innerHTML = '<tr>' + cols.map(c => `<th>${{esc(c)}}</th>`).join('') + '</tr>';

    const fmtCell = (entry) => {{
      if (entry == null) return '—';
      if (typeof entry === 'number') return fmtVal(entry, !isCouncil);
      if (dims.length && dimMode === 'agg') {{
        return dims.map(d => entry[d] != null ? Number(entry[d]).toFixed(1) : '—').join(' / ');
      }}
      const v = extractScore(entry);
      return v != null ? v.toFixed(1) : '—';
    }};

    tbodyEl.innerHTML = members.map((m, idx) => {{
      const color = COLORS[idx % COLORS.length];
      const logoMarkup = isCouncil ? `<span class="logo" style="color:${{color}}">${{LOGOS[m.provider] || LOGOS.generic}}</span>` : '';
      const eff = m.effort ? `<span class="effort">${{esc(m.effort)}}</span>` : '';
      const cells = [
        `<span class="tbl-model">${{logoMarkup}}<span>${{esc(m.model)}}</span>${{eff}}</span>`
      ];
      if (!isCouncil) {{
        const v = roundValue(r, m.id);
        cells.push(`<span class="score-strong">${{esc(fmtVal(v, true))}}</span>`);
      }} else {{
        cells.push(`<span class="score-strong">${{esc(fmtCell(r.scores && r.scores[m.id]))}}</span>`);
      }}
      if (showConfirm) cells.push(esc(fmtCell(r.confirm && r.confirm[m.id])));
      if (showRepeat) cells.push(esc(fmtCell(r.repeat && r.repeat[m.id])));
      if (prevIdx >= 0) {{
        const cur = roundValue(r, m.id);
        const prv = roundValue(rounds[prevIdx], m.id);
        if (cur != null && prv != null) {{
          const d = cur - prv;
          const good = lowerIsBetter ? d < -1e-9 : d > 1e-9;
          const bad = lowerIsBetter ? d > 1e-9 : d < -1e-9;
          const cls = good ? 'delta-pos' : bad ? 'delta-neg' : 'delta-flat';
          const sign = d > 1e-9 ? '+' : '';
          cells.push(`<span class="${{cls}}">${{esc(sign + fmtVal(d, !isCouncil))}}</span>`);
        }} else {{
          cells.push('<span class="delta-flat">—</span>');
        }}
      }}
      const dimStyle = soloId && soloId !== m.id ? ' style="opacity:0.42"' : '';
      return `<tr${{dimStyle}}>` + cells.map(c => `<td>${{c}}</td>`).join('') + '</tr>';
    }}).join('');
  }}

  let hitLayout = null;

  function niceTicks(lo, hi) {{
    const span = Math.max(1e-7, hi - lo);
    const rough = span / 6;
    const pow10 = Math.pow(10, Math.floor(Math.log10(rough)));
    const frac = rough / pow10;
    const niceFrac = frac <= 1 ? 1 : frac <= 2 ? 2 : frac <= 5 ? 5 : 10;
    const step = niceFrac * pow10;
    const start = Math.floor(lo / step) * step;
    const end = Math.ceil(hi / step) * step;
    const ticks = [];
    for (let i = 0; i < 16; i++) {{
      const v = start + i * step;
      if (v > end + step * 1e-4) break;
      ticks.push(Number(v.toPrecision(10)));
    }}
    return {{ ticks, minY: start, maxY: end, step }};
  }}

  function stepDecimals(step) {{
    if (step >= 1 && Math.abs(step - Math.round(step)) < 1e-9) return 0;
    const d = Math.ceil(-Math.log10(Math.max(step, 1e-9)) - 1e-9);
    return Math.max(0, Math.min(6, d));
  }}

  function drawChart() {{
    const width = svg.clientWidth || 712;
    const height = svg.clientHeight || 284;
    const compact = width < 480;
    const padR = compact ? 18 : 22;
    const padT = 18;
    const padB = 40;

    const startIdx = (zoomEl.checked && rounds.length >= 4) ? 1 : 0;
    const visible = rounds.slice(startIdx);
    const n = visible.length;
    if (!n) {{ svg.innerHTML = ''; return; }}

    const allY = [];
    if (DATA.target != null) allY.push(Number(DATA.target));
    visible.forEach(r => {{
      members.forEach(m => {{
        const v = roundValue(r, m.id);
        if (v != null) allY.push(v);
        roundSpreadValues(r, m.id).forEach(sv => allY.push(sv));
      }});
    }});
    if (!allY.length) {{ svg.innerHTML = ''; return; }}
    const rawMin = Math.min(...allY);
    const rawMax = Math.max(...allY);
    const range = rawMax - rawMin;
    const pad = isCouncil ? Math.max(0.2, range * 0.12) : (range > 0 ? range * 0.12 : Math.max(Math.abs(rawMax) * 0.1, 1));
    const {{ ticks, minY, maxY, step }} = niceTicks(rawMin - pad, rawMax + pad);
    const tickDec = Math.max(scalarDecimals, stepDecimals(step));
    const maxTickLen = Math.max(...ticks.map(t => Number(t).toFixed(tickDec).length));
    const padL = Math.max(compact ? 36 : 44, Math.ceil(maxTickLen * 6.8 + 14));

    const innerW = Math.max(120, width - padL - padR);
    const innerH = Math.max(120, height - padT - padB);
    const dx = n > 1 ? innerW / (n - 1) : 0;
    const xAt = (visIdx) => n > 1 ? padL + visIdx * dx : padL + innerW / 2;
    const yAt = (val) => padT + ((maxY - val) / Math.max(1e-9, maxY - minY)) * innerH;

    hitLayout = {{ startIdx, padL, dx, n }};

    let out = '';

    visible.forEach((r, vi) => {{
      if (statusKind(r.status) === 'reverted') {{
        const bandW = Math.max(12, Math.min(dx * 0.72, 34));
        out += `<rect x="${{(xAt(vi) - bandW / 2).toFixed(1)}}" y="${{padT}}" width="${{bandW.toFixed(1)}}" height="${{innerH}}" rx="3" fill="var(--bad)" opacity="0.055"/>`;
      }}
    }});

    if (selectedIdx >= startIdx) {{
      const vi = selectedIdx - startIdx;
      const colW = Math.max(18, Math.min(dx * 0.76, 38));
      out += `<rect x="${{(xAt(vi) - colW / 2).toFixed(1)}}" y="${{padT}}" width="${{colW.toFixed(1)}}" height="${{innerH}}" rx="5" fill="var(--ink)" opacity="0.06"/>`;
    }}

    ticks.forEach(t => {{
      const y = yAt(t);
      const isTargetTick = DATA.target != null && Math.abs(t - Number(DATA.target)) < (maxY - minY) * 1e-4;
      if (!isTargetTick) {{
        out += `<line x1="${{padL}}" y1="${{y.toFixed(1)}}" x2="${{(width - padR).toFixed(1)}}" y2="${{y.toFixed(1)}}" stroke="var(--line)" stroke-width="1"/>`;
      }}
      out += `<text x="${{padL - 7}}" y="${{(y + 3.5).toFixed(1)}}" text-anchor="end" class="axis-tick">${{esc(Number(t).toFixed(tickDec))}}</text>`;
    }});

    if (DATA.target != null) {{
      const targetVal = Number(DATA.target);
      const ty = yAt(targetVal);
      const nearEndDist = (slice) => {{
        let best = Infinity;
        slice.forEach(r => members.forEach(m => {{
          const v = roundValue(r, m.id);
          if (v != null) best = Math.min(best, Math.abs(yAt(v) - ty));
        }}));
        return best;
      }};
      const spanCnt = Math.max(1, Math.min(3, Math.ceil(n / 4)));
      const leftClear = nearEndDist(visible.slice(0, spanCnt));
      const rightClear = nearEndDist(visible.slice(-spanCnt));
      const placeLeft = leftClear >= rightClear;
      const lblX = placeLeft ? (padL + 4) : (width - padR);
      const lblAnchor = placeLeft ? 'start' : 'end';
      const lblY = ty < padT + 14 ? (ty + 13) : (ty - 5);
      out += `<line x1="${{padL}}" y1="${{ty.toFixed(1)}}" x2="${{(width - padR).toFixed(1)}}" y2="${{ty.toFixed(1)}}" stroke="var(--ink)" stroke-opacity="0.5" stroke-width="1.3" stroke-dasharray="5 4"/>`;
      out += `<text x="${{lblX.toFixed(1)}}" y="${{lblY.toFixed(1)}}" text-anchor="${{lblAnchor}}" class="target-lbl">Target ${{esc(fmtVal(targetVal, true))}}</text>`;
    }}

    const labelEvery = compact && n > 10 ? 2 : 1;
    visible.forEach((r, vi) => {{
      const globalIdx = startIdx + vi;
      const x = xAt(vi);
      const isSel = globalIdx === selectedIdx;
      const showLbl = isSel || vi === 0 || vi === n - 1 || (vi % labelEvery === 0);
      if (showLbl) {{
        out += `<text x="${{x.toFixed(1)}}" y="${{(padT + innerH + 18).toFixed(1)}}" text-anchor="middle" class="axis-tick${{isSel ? ' active' : ''}}">${{esc(r.label)}}</text>`;
      }}
      if (statusKind(r.status) === 'reverted') {{
        out += `<text x="${{x.toFixed(1)}}" y="${{(padT + innerH + 33).toFixed(1)}}" text-anchor="middle" class="rev-x">×</text>`;
      }}
    }});

    const order = members.map((m, idx) => ({{ m, idx }}));
    order.sort((a, b) => (a.m.id === soloId ? 1 : 0) - (b.m.id === soloId ? 1 : 0));

    order.forEach(({{ m, idx }}) => {{
      const color = COLORS[idx % COLORS.length];
      const shape = SHAPES[idx % SHAPES.length];
      const isDim = soloId && soloId !== m.id;
      const opacity = isDim ? 0.16 : 1;

      out += `<g opacity="${{opacity}}">`;

      if (isCouncil) {{
        visible.forEach((r, vi) => {{
          const sp = roundSpreadValues(r, m.id);
          if (sp.length >= 2) {{
            const lo = Math.min(...sp), hi = Math.max(...sp);
            if (hi - lo > 0.01) {{
              const x = xAt(vi);
              out += `<line x1="${{x.toFixed(1)}}" y1="${{yAt(hi).toFixed(1)}}" x2="${{x.toFixed(1)}}" y2="${{yAt(lo).toFixed(1)}}" stroke="${{color}}" stroke-width="2" stroke-opacity="0.34" stroke-linecap="round"/>`;
            }}
          }}
        }});
      }}

      const frontierPts = [];
      visible.forEach((r, vi) => {{
        if (!isKeptOnFrontier(r)) return;
        const v = roundValue(r, m.id);
        if (v == null) return;
        frontierPts.push({{ vi, x: xAt(vi), y: yAt(v), kind: statusKind(r.status) }});
      }});
      for (let i = 1; i < frontierPts.length; i++) {{
        const a = frontierPts[i - 1], b = frontierPts[i];
        const isRecheckSeg = b.kind === 'recheck';
        out += `<line x1="${{a.x.toFixed(1)}}" y1="${{a.y.toFixed(1)}}" x2="${{b.x.toFixed(1)}}" y2="${{b.y.toFixed(1)}}" stroke="${{color}}" stroke-width="${{isRecheckSeg ? 1.7 : 2.2}}"${{isRecheckSeg ? ' stroke-dasharray="3.5 3"' : ''}} stroke-linecap="round"/>`;
      }}

      visible.forEach((r, vi) => {{
        const v = roundValue(r, m.id);
        if (v == null) return;
        const globalIdx = startIdx + vi;
        const kept = isKeptOnFrontier(r);
        const rad = globalIdx === selectedIdx ? 4.6 : (kept ? 3.4 : 3.2);
        out += markerSvg(shape, xAt(vi), yAt(v), rad, color, kept);
      }});

      out += '</g>';
    }});

    svg.setAttribute('aria-label', DATA.title);
    svg.innerHTML = out;
  }}

  function pickFromClientX(clientX) {{
    if (!hitLayout) return;
    const rect = svg.getBoundingClientRect();
    const relX = clientX - rect.left;
    const vi = hitLayout.dx > 0
      ? Math.max(0, Math.min(hitLayout.n - 1, Math.round((relX - hitLayout.padL) / hitLayout.dx)))
      : 0;
    const nextIdx = hitLayout.startIdx + vi;
    if (nextIdx !== selectedIdx) {{
      selectedIdx = nextIdx;
      buildLegend();
      drawChart();
      renderInspector();
    }}
  }}

  svg.addEventListener('pointerdown', (e) => pickFromClientX(e.clientX));
  svg.addEventListener('pointermove', (e) => {{
    if (e.pointerType === 'mouse') pickFromClientX(e.clientX);
  }});
  svg.addEventListener('keydown', (e) => {{
    if (e.key === 'ArrowLeft' && selectedIdx > 0) {{
      e.preventDefault();
      selectedIdx -= 1;
      renderAll();
    }} else if (e.key === 'ArrowRight' && selectedIdx < rounds.length - 1) {{
      e.preventDefault();
      selectedIdx += 1;
      renderAll();
    }}
  }});
  selEl.addEventListener('change', () => {{
    selectedIdx = Number(selEl.value);
    renderAll();
  }});
  zoomEl.addEventListener('change', () => {{
    if (zoomEl.checked && selectedIdx === 0 && rounds.length > 1) selectedIdx = 1;
    renderAll();
  }});

  function renderAll() {{
    buildHeader();
    buildControls();
    buildLegend();
    buildKeys();
    populateSelect();
    drawChart();
    renderInspector();
  }}

  renderAll();
  if (typeof ResizeObserver !== 'undefined') {{
    new ResizeObserver(() => drawChart()).observe(svg);
  }}
}})();
</script>
</body>
</html>
'''


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json(path_str: str) -> Any:
    try:
        if path_str == '-':
            return json.load(sys.stdin)
        return json.loads(Path(path_str).read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise PlotError('cannot read JSON {}: {}'.format(path_str, error)) from None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, help='JSON input file (or - for stdin)')
    parser.add_argument('--output', default='-', help='Output HTML path (or - for stdout)')
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data = _read_json(args.input)
        document = render_html(data)
        if args.output == '-':
            sys.stdout.write(document)
        else:
            out_path = Path(args.output).expanduser().resolve()
            _atomic_write_text(out_path, document)
            print(str(out_path))
        return 0
    except (PlotError, OSError) as error:
        print('plot.py: {}'.format(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
