#!/usr/bin/env python3
"""Mechanical bookkeeping for hillclimb council votes, quote checks, scoring, trims, and tables."""
from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import sys
import tempfile
from typing import Any
import unicodedata


IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp', '.gif', '.bmp', '.svg')
TEXT_SUFFIXES = ('.txt', '.md', '.text', '.json')
BINARY_SUFFIXES = IMAGE_SUFFIXES + ('.pdf', '.ico', '.woff', '.woff2', '.ttf', '.otf', '.mp4', '.webm', '.zip')
BALLOT_PREFIX = 'hc-ballot-'


class BallotError(ValueError):
    pass


def _is_in_git_checkout(path: Path) -> bool:
    resolved = path.resolve()
    for candidate in (resolved,) + tuple(resolved.parents):
        if (candidate / '.git').exists():
            return True
    return False


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _validate_filename(filename: str) -> str:
    if not filename or '/' in filename or '\\' in filename or filename in ('.', '..') or Path(filename).name != filename:
        raise BallotError('--filename must be a plain basename: {!r}'.format(filename))
    return filename


def _neutral_single_filename(source: Path, explicit: str | None) -> str | None:
    if not source.is_file():
        return None
    if explicit is not None:
        return _validate_filename(explicit)
    return 'document' + source.suffix.lower()


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump(payload, handle, indent=2, sort_keys=False)
            handle.write('\n')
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
        raise BallotError('cannot read JSON {}: {}'.format(path_str, error)) from None


def _parse_kv(items: list[str], flag: str) -> list[tuple[str, Path]]:
    parsed: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for item in items:
        name, sep, raw_path = item.partition('=')
        if not sep or not name or not raw_path:
            raise BallotError('{} takes NAME=PATH: {!r}'.format(flag, item))
        if name in seen:
            raise BallotError('duplicate name for {}: {!r}'.format(flag, name))
        seen.add(name)
        parsed.append((name, Path(raw_path).expanduser().resolve()))
    return parsed


def _digest_path(path: Path) -> str:
    if not path.exists():
        raise BallotError('path does not exist: {}'.format(path))
    hasher = hashlib.sha256()
    if path.is_file():
        hasher.update(b'file\0')
        hasher.update(path.read_bytes())
        return hasher.hexdigest()
    if path.is_dir():
        hasher.update(b'dir\0')
        files = sorted(
            (p.relative_to(path).as_posix(), p)
            for p in path.rglob('*')
            if p.is_file()
        )
        for rel, file_path in files:
            data = file_path.read_bytes()
            hasher.update(rel.encode('utf-8'))
            hasher.update(b'\0')
            hasher.update(str(len(data)).encode('ascii'))
            hasher.update(b'\0')
            hasher.update(hashlib.sha256(data).digest())
            hasher.update(b'\0')
        return hasher.hexdigest()
    raise BallotError('unsupported path type: {}'.format(path))


def _copy_version(source: Path, dest_dir: Path, filename: str | None = None) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    if source.is_file():
        target_name = filename or source.name
        shutil.copy2(source, dest_dir / target_name)
        return
    for item in sorted(source.rglob('*')):
        rel = item.relative_to(source)
        target = dest_dir / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        elif item.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _unique_label(used: set[str]) -> str:
    while True:
        label = 'v-' + secrets.token_hex(4)
        if label not in used:
            used.add(label)
            return label


def create_ballot(
    versions: list[tuple[str, Path]],
    map_path: Path,
    confirm: bool = False,
    tmp_root: Path | None = None,
    filename: str | None = None,
) -> dict[str, Any]:
    if not versions:
        raise BallotError('at least one --version is required')
    version_names = {name for name, _ in versions}
    if 'start' in version_names and ('new' in version_names or 'best' in version_names):
        raise BallotError('start cannot be combined with new or best in a ballot')
    root = tmp_root.expanduser().resolve() if tmp_root is not None else Path(tempfile.gettempdir()).resolve()
    if not root.exists():
        raise BallotError('tmp root does not exist: {}'.format(root))
    if _is_in_git_checkout(root):
        raise BallotError('ballot directory must be outside any Git checkout: {}'.format(root))

    if filename is not None:
        _validate_filename(filename)

    digests: dict[str, list[str]] = {}
    sources = dict(versions)
    for name, source in versions:
        digest = _digest_path(source)
        digests.setdefault(digest, []).append(name)

    filenames_by_name = {name: _neutral_single_filename(source, filename) for name, source in versions}
    unique_single_names = {fn for fn in filenames_by_name.values() if fn is not None}
    shared_filename = next(iter(unique_single_names)) if len(unique_single_names) == 1 else None

    canonical_by_name: dict[str, str] = {}
    identical_groups: list[list[str]] = []
    for group in digests.values():
        canonical = 'best' if 'best' in group else group[0]
        ordered = [canonical] + [name for name in group if name != canonical]
        for name in ordered:
            canonical_by_name[name] = canonical
        if len(ordered) > 1:
            identical_groups.append(ordered)

    canonical_names = []
    for name, _ in versions:
        c = canonical_by_name[name]
        if c not in canonical_names:
            canonical_names.append(c)

    ballot_dir = Path(tempfile.mkdtemp(prefix=BALLOT_PREFIX, dir=str(root))).resolve()
    confirm_dir: Path | None = None
    if confirm:
        confirm_dir = Path(tempfile.mkdtemp(prefix=BALLOT_PREFIX + 'confirm-', dir=str(root))).resolve()

    resolved_map = map_path.expanduser().resolve()
    if _is_within(resolved_map, ballot_dir) or (confirm_dir is not None and _is_within(resolved_map, confirm_dir)):
        shutil.rmtree(ballot_dir, ignore_errors=True)
        if confirm_dir is not None:
            shutil.rmtree(confirm_dir, ignore_errors=True)
        raise BallotError('--map must be outside the ballot directories')

    rng = secrets.SystemRandom()
    used_labels: set[str] = set()

    primary_order = list(canonical_names)
    rng.shuffle(primary_order)
    primary_labels: dict[str, str] = {}
    for name in primary_order:
        label = _unique_label(used_labels)
        primary_labels[name] = label
        _copy_version(sources[name], ballot_dir / label, filename=filenames_by_name[name])

    confirm_labels_by_name: dict[str, str] = {}
    if confirm_dir is not None:
        confirm_order = list(canonical_names)
        rng.shuffle(confirm_order)
        for name in confirm_order:
            label = _unique_label(used_labels)
            confirm_labels_by_name[name] = label
            _copy_version(sources[name], confirm_dir / label, filename=filenames_by_name[name])

    versions_meta: dict[str, dict[str, Any]] = {}
    for name, source in versions:
        canonical = canonical_by_name[name]
        is_dup = canonical != name
        versions_meta[name] = {
            'source': str(source),
            'filename': filenames_by_name[canonical],
            'label': None if is_dup else primary_labels[name],
            'confirm_label': None if (is_dup or confirm_dir is None) else confirm_labels_by_name[name],
            'same_as': canonical if is_dup else None,
        }

    result = {
        'ballot_dir': str(ballot_dir),
        'confirm_dir': str(confirm_dir) if confirm_dir is not None else None,
        'filename': shared_filename,
        'versions': versions_meta,
        'labels': {label: name for name, label in primary_labels.items()},
        'confirm_labels': {label: name for name, label in confirm_labels_by_name.items()},
        'identical_groups': identical_groups,
    }
    _atomic_write_json(resolved_map, result)
    return result


def _is_spaceless_script_char(ch: str) -> bool:
    code = ord(ch)
    return (
        (0x3400 <= code <= 0x4DBF)       # CJK Extension A
        or (0x4E00 <= code <= 0x9FFF)    # CJK Unified Ideographs
        or (0xF900 <= code <= 0xFAFF)    # CJK Compatibility Ideographs
        or (0x20000 <= code <= 0x2EBEF)  # CJK Extensions B-F
        or (0x3040 <= code <= 0x309F)    # Hiragana
        or (0x30A0 <= code <= 0x30FF)    # Katakana
        or (0x31F0 <= code <= 0x31FF)    # Katakana Phonetic Extensions
        or (0x0E00 <= code <= 0x0E7F)    # Thai
        or (0x0E80 <= code <= 0x0EFF)    # Lao
        or (0x1780 <= code <= 0x17FF)    # Khmer
        or (0x1000 <= code <= 0x109F)    # Myanmar
        or (0x0F00 <= code <= 0x0FFF)    # Tibetan
    )


def tokenize_words(text: str) -> list[str]:
    normalized = unicodedata.normalize('NFKC', text).casefold()
    tokens: list[str] = []
    buf: list[str] = []
    for ch in normalized:
        if not ch.isalnum():
            if buf:
                tokens.append(''.join(buf))
                buf.clear()
            continue
        if _is_spaceless_script_char(ch):
            if buf:
                tokens.append(''.join(buf))
                buf.clear()
            tokens.append(ch)
        else:
            buf.append(ch)
    if buf:
        tokens.append(''.join(buf))
    return tokens


def match_quote_tokens(quote_tokens: list[str], text_tokens: list[str]) -> str:
    """Return 'exact', 'fuzzy', or 'absent' for quote_tokens inside text_tokens."""
    n = len(quote_tokens)
    if n == 0 or not text_tokens:
        return 'absent'
    needle = '\x00' + '\x00'.join(quote_tokens) + '\x00'
    haystack = '\x00' + '\x00'.join(text_tokens) + '\x00'
    if needle in haystack:
        return 'exact'
    allowance = n // 5
    if allowance <= 0:
        return 'absent'
    # Sellers' algorithm for minimum Levenshtein edit distance of quote_tokens to any contiguous slice.
    dp = list(range(n + 1))
    for tw in text_tokens:
        new_dp = [0] * (n + 1)
        prev_diag = 0
        for r in range(1, n + 1):
            cost = 0 if quote_tokens[r - 1] == tw else 1
            best = dp[r] + 1
            ins = new_dp[r - 1] + 1
            sub = prev_diag + cost
            if ins < best:
                best = ins
            if sub < best:
                best = sub
            prev_diag = dp[r]
            new_dp[r] = best
        dp = new_dp
        if dp[n] <= allowance:
            return 'fuzzy'
    return 'absent'


def _load_raw_text_files(path: Path, single_filename: str | None = None) -> dict[str, str]:
    """Return {posix_rel_path: raw_text} for UTF-8 text files under path, skipping binary files."""
    if not path.exists():
        raise BallotError('text path does not exist: {}'.format(path))
    result: dict[str, str] = {}
    if path.is_file():
        if path.suffix.lower() in BINARY_SUFFIXES:
            return result
        raw = path.read_bytes()
        if b'\x00' in raw:
            return result
        try:
            text = raw.decode('utf-8')
        except UnicodeDecodeError:
            return result
        result[single_filename or path.name] = text
        return result
    if path.is_dir():
        for file_path in sorted(path.rglob('*')):
            if not file_path.is_file():
                continue
            if file_path.suffix.lower() in BINARY_SUFFIXES:
                continue
            raw = file_path.read_bytes()
            if b'\x00' in raw:
                continue
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                continue
            rel = file_path.relative_to(path).as_posix()
            result[rel] = text
        return result
    return result


def _load_text_files(path: Path, single_filename: str | None = None) -> dict[str, list[str]]:
    """Return {posix_rel_path: tokens} for UTF-8 text files under path, skipping binary files."""
    return {rel: tokenize_words(text) for rel, text in _load_raw_text_files(path, single_filename=single_filename).items()}


def _strip_known_suffixes(rel_path: str) -> str:
    lowered = rel_path.lower()
    changed = True
    while changed:
        changed = False
        for suffix in TEXT_SUFFIXES + IMAGE_SUFFIXES:
            if lowered.endswith(suffix):
                rel_path = rel_path[:-len(suffix)]
                lowered = lowered[:-len(suffix)]
                changed = True
                break
    return rel_path


def _select_file_tokens(file_map: dict[str, list[str]], flaw_file: str | None) -> list[list[str]]:
    if not flaw_file:
        return []
    normalized = flaw_file.replace('\\', '/').lstrip('./')
    if normalized in file_map:
        return [file_map[normalized]]
    target_stem = _strip_known_suffixes(normalized)
    exact_stem_matches = [
        tokens for rel, tokens in file_map.items()
        if _strip_known_suffixes(rel) == target_stem
    ]
    if exact_stem_matches:
        return exact_stem_matches
    if '/' in normalized:
        return []
    base_stem = _strip_known_suffixes(normalized)
    return [
        tokens for rel, tokens in file_map.items()
        if _strip_known_suffixes(Path(rel).name) == base_stem
    ]


def _match_in_version(
    quote_tokens: list[str],
    file_map: dict[str, list[str]],
    flaw_file: str | None,
    limit_file: bool,
) -> str:
    if not quote_tokens:
        return 'absent'
    candidates = _select_file_tokens(file_map, flaw_file) if limit_file else list(file_map.values())
    best = 'absent'
    for tokens in candidates:
        status = match_quote_tokens(quote_tokens, tokens)
        if status == 'exact':
            return 'exact'
        if status == 'fuzzy':
            best = 'fuzzy'
    return best


def _resolve_version_key(key: str, label_map: dict[str, Any] | None) -> str:
    if label_map is None:
        return key
    labels = label_map.get('labels') or {}
    if key in labels:
        return labels[key]
    confirm_labels = label_map.get('confirm_labels') or {}
    if key in confirm_labels:
        return confirm_labels[key]
    return key


def _canonical_version(name: str, label_map: dict[str, Any] | None) -> str:
    if label_map is None:
        return name
    meta = (label_map.get('versions') or {}).get(name)
    if isinstance(meta, dict) and meta.get('same_as'):
        return str(meta['same_as'])
    return name


def _version_filename(
    label_map: dict[str, Any] | None,
    version_name: str,
    explicit_filename: str | None = None,
) -> str | None:
    if explicit_filename is not None:
        return explicit_filename
    if isinstance(label_map, dict):
        meta = (label_map.get('versions') or {}).get(version_name)
        if isinstance(meta, dict) and meta.get('filename'):
            return str(meta['filename'])
        if label_map.get('filename'):
            return str(label_map['filename'])
    return None


def _load_ballot_texts(
    label_map: dict[str, Any] | None,
    explicit_texts: list[tuple[str, Path]],
    single_filename: str | None = None,
) -> dict[str, dict[str, list[str]]]:
    texts: dict[str, dict[str, list[str]]] = {}
    if label_map is not None:
        ballot_dir_raw = label_map.get('ballot_dir')
        ballot_dir = Path(ballot_dir_raw) if ballot_dir_raw else None
        for name, meta in (label_map.get('versions') or {}).items():
            if meta.get('same_as'):
                continue
            label = meta.get('label')
            copy_path = (ballot_dir / label) if (ballot_dir is not None and label) else None
            if copy_path is not None and copy_path.exists():
                loaded = _load_text_files(copy_path)
            else:
                source = Path(meta['source'])
                ver_filename = _version_filename(label_map, name, single_filename)
                loaded = _load_text_files(source, single_filename=ver_filename) if source.exists() else {}
            if loaded:
                texts[name] = loaded
    for name, path in explicit_texts:
        ver_filename = _version_filename(label_map, name, single_filename)
        loaded = _load_text_files(path, single_filename=ver_filename)
        if loaded:
            texts[name] = loaded
        else:
            texts.pop(name, None)
    if label_map is not None:
        for name, meta in (label_map.get('versions') or {}).items():
            same_as = meta.get('same_as')
            if same_as and name not in texts and same_as in texts:
                texts[name] = texts[same_as]
    return texts


def _evaluate_flaw_list(
    flaws: list[dict[str, Any]],
    own_version: str,
    target_file_map: dict[str, list[str]],
    other_ballot_texts: dict[str, dict[str, list[str]]],
    limit_file: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    absent: list[dict[str, Any]] = []
    present: list[dict[str, Any]] = []
    for index, flaw in enumerate(flaws):
        quote = flaw.get('quote') if isinstance(flaw, dict) else None
        flaw_file = flaw.get('file') if isinstance(flaw, dict) else None
        severity = flaw.get('severity') if isinstance(flaw, dict) else None
        quote_str = quote if isinstance(quote, str) else ''
        q_tokens = tokenize_words(quote_str)
        entry = {
            'version': own_version,
            'index': index,
            'file': flaw_file,
            'quote': quote_str,
            'severity': severity,
        }
        if not q_tokens:
            entry['reason'] = 'empty_quote'
            absent.append(entry)
            continue
        status = _match_in_version(q_tokens, target_file_map, flaw_file, limit_file)
        if status == 'absent':
            entry['reason'] = 'not_found'
            absent.append(entry)
        elif status == 'exact':
            entry['match'] = 'exact'
            present.append(entry)
        else:
            exact_others = [
                other_name for other_name, other_map in other_ballot_texts.items()
                if _match_in_version(q_tokens, other_map, flaw_file, limit_file) == 'exact'
            ]
            if exact_others:
                entry['reason'] = 'exact_in_other_version'
                entry['exact_other_versions'] = exact_others
                absent.append(entry)
            else:
                entry['match'] = 'fuzzy'
                present.append(entry)
    return absent, present


def check_quotes(
    flaws_by_member: dict[str, dict[str, list[dict[str, Any]]]],
    label_map: dict[str, Any] | None = None,
    explicit_texts: list[tuple[str, Path]] | None = None,
    target_text: Path | None = None,
    limit_file: bool = False,
    visual: bool = False,
    filename: str | None = None,
) -> dict[str, Any]:
    validated_filename = _validate_filename(filename) if filename is not None else None
    target_filename = _version_filename(label_map, 'new', validated_filename)
    ballot_texts = _load_ballot_texts(label_map, explicit_texts or [], single_filename=validated_filename)
    external_map = _load_text_files(target_text, single_filename=target_filename) if target_text is not None else None

    absent_out: dict[str, list[dict[str, Any]]] = {}
    present_out: dict[str, list[dict[str, Any]]] = {}
    skipped_versions: set[str] = set()
    quoted_other_version: dict[str, dict[str, str]] = {}

    for member, per_version in flaws_by_member.items():
        if not isinstance(per_version, dict):
            raise BallotError('flaws for member {!r} must be an object mapping version to flaw list'.format(member))
        absent_out[member] = []
        present_out[member] = []
        for raw_version, flaw_list in per_version.items():
            if not isinstance(flaw_list, list):
                raise BallotError('flaws for {!r}/{!r} must be a list'.format(member, raw_version))
            version = _resolve_version_key(raw_version, label_map)
            canonical = _canonical_version(version, label_map)

            if external_map is not None:
                target_map = external_map
            else:
                if version not in ballot_texts:
                    skipped_versions.add(version)
                    continue
                target_map = ballot_texts[version]

            other_texts = {
                other_name: other_map
                for other_name, other_map in ballot_texts.items()
                if _canonical_version(other_name, label_map) != canonical
            }
            absent, present = _evaluate_flaw_list(
                flaw_list, version, target_map, other_texts, limit_file=limit_file
            )
            absent_out[member].extend(absent)
            present_out[member].extend(present)

            # Cross-version judge quoting check (always evaluated with limit_file=True against ballot versions).
            if external_map is None and other_texts and flaw_list:
                limited_absent, _ = _evaluate_flaw_list(
                    flaw_list, version, target_map, other_texts, limit_file=True
                )
                if len(limited_absent) >= 2 and 2 * len(limited_absent) > len(flaw_list):
                    visual_ok = True
                    if visual:
                        for item in limited_absent:
                            q_tokens = tokenize_words(item['quote'])
                            if q_tokens and _match_in_version(q_tokens, target_map, item['file'], limit_file=False) == 'exact':
                                visual_ok = False
                                break
                    if visual_ok:
                        for other_name, other_map in other_texts.items():
                            other_canonical = _canonical_version(other_name, label_map)
                            others_of_other = {
                                k: v for k, v in ballot_texts.items()
                                if _canonical_version(k, label_map) != other_canonical
                            }
                            other_absent, _ = _evaluate_flaw_list(
                                limited_absent, other_name, other_map, others_of_other, limit_file=True
                            )
                            if not other_absent:
                                quoted_other_version.setdefault(member, {})[version] = other_name
                                break

    return {
        'absent': absent_out,
        'present': present_out,
        'skipped_versions': sorted(skipped_versions),
        'quoted_other_version': quoted_other_version,
    }


def _to_decimal(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise BallotError('invalid score for {}: {!r}'.format(label, value))
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        raise BallotError('invalid score for {}: {!r}'.format(label, value)) from None
    if not dec.is_finite():
        raise BallotError('non-finite score for {}: {!r}'.format(label, value))
    return dec


def _to_raw_judge_score(value: Any, label: str) -> Decimal:
    dec = _to_decimal(value, label)
    if dec < Decimal('0') or dec > Decimal('10'):
        raise BallotError('judge score out of 0..10 range for {}: {!r}'.format(label, value))
    if dec != dec.quantize(Decimal('0.1')):
        raise BallotError('judge score must have at most one decimal place for {}: {!r}'.format(label, value))
    return dec


def _to_effective_score(value: Any, label: str) -> tuple[Decimal, frozenset[str] | None]:
    if isinstance(value, dict):
        if not value:
            raise BallotError('empty multi-axis score for {}'.format(label))
        axes: list[str] = []
        axis_scores: list[Decimal] = []
        for axis_name, axis_val in value.items():
            if not isinstance(axis_name, str) or not axis_name.strip():
                raise BallotError('invalid axis name for {}: {!r}'.format(label, axis_name))
            axes.append(axis_name)
            axis_scores.append(_to_raw_judge_score(axis_val, '{}.{}'.format(label, axis_name)))
        return min(axis_scores), frozenset(axes)
    return _to_raw_judge_score(value, label), None


def _normalize_scores(
    raw_scores: dict[str, Any],
    members: list[str],
    label_map: dict[str, Any] | None,
    use_confirm: bool = False,
) -> tuple[dict[str, dict[str, Decimal] | None], list[str]]:
    labels_lookup: dict[str, str] = {}
    same_as: dict[str, str] = {}
    if label_map is not None:
        labels_lookup = dict(label_map.get('confirm_labels' if use_confirm else 'labels') or {})
        for name, meta in (label_map.get('versions') or {}).items():
            if isinstance(meta, dict) and meta.get('same_as'):
                same_as[name] = str(meta['same_as'])

    normalized: dict[str, dict[str, Decimal] | None] = {}
    missing: list[str] = []
    for member in members:
        entry = raw_scores.get(member)
        if not isinstance(entry, dict) or not entry:
            normalized[member] = None
            missing.append(member)
            continue
        mapped: dict[str, Decimal] = {}
        expected_axes: frozenset[str] | None = None
        axes_seen = False
        for k, v in entry.items():
            if v is None:
                continue
            v_name = labels_lookup.get(k, k)
            score_val, axis_keys = _to_effective_score(v, '{}.{}'.format(member, k))
            if not axes_seen:
                expected_axes = axis_keys
                axes_seen = True
            elif axis_keys != expected_axes:
                raise BallotError('member {!r} must use identical axes across all versions in a vote'.format(member))
            mapped[v_name] = score_val
        for dup_name, canonical in same_as.items():
            if dup_name not in mapped and canonical in mapped:
                mapped[dup_name] = mapped[canonical]
        if not mapped:
            normalized[member] = None
            missing.append(member)
        else:
            normalized[member] = mapped
    return normalized, missing


def _vote_complete_for(scores: dict[str, dict[str, Decimal] | None], required: tuple[str, ...]) -> bool:
    for member_scores in scores.values():
        if member_scores is None:
            return False
        if any(ver not in member_scores for ver in required):
            return False
    return True


def _favors(
    scores: dict[str, dict[str, Decimal] | None],
    challenger: str = 'new',
    incumbent: str = 'best',
) -> bool:
    deltas = [m_scores[challenger] - m_scores[incumbent] for m_scores in scores.values() if m_scores is not None]
    return bool(deltas) and all(d >= Decimal('0') for d in deltas) and any(d > Decimal('0') for d in deltas)


def _strong_gain(
    scores: dict[str, dict[str, Decimal] | None],
    challenger: str = 'new',
    incumbent: str = 'best',
) -> bool:
    deltas = [m_scores[challenger] - m_scores[incumbent] for m_scores in scores.values() if m_scores is not None]
    return bool(deltas) and all(d >= Decimal('0.5') for d in deltas)


def _pick_winner(
    candidates: list[str],
    scores: dict[str, dict[str, Decimal] | None],
    members: list[str],
) -> str:
    def _rank(candidate: str) -> tuple[Decimal, Decimal, Decimal]:
        member_scores = [scores[m][candidate] for m in members]
        member_deltas = [scores[m][candidate] - scores[m]['best'] for m in members]
        return (min(member_scores), sum(member_scores, Decimal('0')), min(member_deltas))

    return max(candidates, key=_rank)


def _is_default_ref_name(name: str) -> bool:
    return name == 'ref' or name.startswith('ref-') or name.startswith('ref_')


def _validate_explore_args(
    candidates: list[str] | None,
    references: list[str] | None,
    kind: str,
) -> tuple[list[str], list[str]]:
    if kind != 'explore':
        if candidates:
            raise BallotError('--candidates is only valid with --kind explore')
        if references:
            raise BallotError('--references is only valid with --kind explore')
        return [], []
    if not candidates:
        raise BallotError('--kind explore requires --candidates with at least one candidate')
    cleaned_cands: list[str] = []
    seen_cands: set[str] = set()
    for raw in candidates:
        name = raw.strip()
        if not name:
            continue
        if name in ('best', 'start') or _is_default_ref_name(name):
            raise BallotError('--candidates cannot include reserved version {!r}'.format(name))
        if name in seen_cands:
            raise BallotError('duplicate candidate in --candidates: {!r}'.format(name))
        seen_cands.add(name)
        cleaned_cands.append(name)
    if not cleaned_cands:
        raise BallotError('--kind explore requires --candidates with at least one candidate')

    cleaned_refs: list[str] = []
    seen_refs: set[str] = set()
    for raw in references or []:
        name = raw.strip()
        if not name:
            continue
        if name in ('best', 'start'):
            raise BallotError('--references cannot include reserved version {!r}'.format(name))
        if name in seen_cands:
            raise BallotError('version {!r} cannot appear in both --candidates and --references'.format(name))
        if name in seen_refs:
            raise BallotError('duplicate reference in --references: {!r}'.format(name))
        seen_refs.add(name)
        cleaned_refs.append(name)
    return cleaned_cands, cleaned_refs


def _validate_explore_versions(
    explore_candidates: list[str],
    explicit_refs: list[str],
    label_map: dict[str, Any] | None,
    *votes: dict[str, dict[str, Decimal] | None] | None,
) -> None:
    if label_map is not None:
        map_versions = set((label_map.get('versions') or {}).keys())
        for cand in explore_candidates:
            if cand not in map_versions:
                raise BallotError('candidate {!r} is not in label map'.format(cand))
        for ref in explicit_refs:
            if ref not in map_versions:
                raise BallotError('reference {!r} is not in label map'.format(ref))
        allowed_refs = set(explicit_refs) | {v for v in map_versions if _is_default_ref_name(v)}
        extra = map_versions - {'best', 'start'} - set(explore_candidates) - allowed_refs
        if extra:
            raise BallotError(
                'ballot contains versions not listed in --candidates or --references: {}'.format(', '.join(sorted(extra)))
            )
    observed: set[str] = set()
    for vote_map in votes:
        if vote_map is None:
            continue
        for member_scores in vote_map.values():
            if member_scores is not None:
                observed.update(member_scores.keys())
    if observed:
        allowed_refs = set(explicit_refs) | {v for v in observed if _is_default_ref_name(v)}
        extra_obs = observed - {'best', 'start'} - set(explore_candidates) - allowed_refs
        if extra_obs:
            raise BallotError(
                'scores contain versions not listed in --candidates or --references: {}'.format(
                    ', '.join(sorted(extra_obs))
                )
            )


def _extract_target_check_quotes_flaws(
    raw_flaws: Any,
    members: list[str],
    primary: dict[str, dict[str, Decimal] | None],
    label_map: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not (
        isinstance(raw_flaws, dict)
        and isinstance(raw_flaws.get('present'), dict)
        and isinstance(raw_flaws.get('absent'), dict)
    ):
        raise BallotError('--flaws for --kind target must be check-quotes JSON output')

    skipped = raw_flaws.get('skipped_versions') or []
    if not isinstance(skipped, list):
        raise BallotError('check-quotes skipped_versions must be a list')
    map_versions = (label_map.get('versions') or {}) if label_map is not None else None
    for raw_ver in skipped:
        ver = _canonical_version(_resolve_version_key(str(raw_ver), label_map), label_map)
        if ver == 'best':
            raise BallotError('cannot confirm target stop: best was skipped by check-quotes (pass --text for visual ballots)')
        if map_versions is not None and ver not in map_versions:
            raise BallotError('cannot confirm target stop: unknown skipped version {!r} in check-quotes output'.format(raw_ver))

    quoted_other = raw_flaws.get('quoted_other_version') or {}
    if not isinstance(quoted_other, dict):
        raise BallotError('check-quotes quoted_other_version must be an object')
    for member in members:
        per_ver = quoted_other.get(member)
        if not isinstance(per_ver, dict):
            continue
        flagged_best = any(
            _canonical_version(_resolve_version_key(str(raw_ver), label_map), label_map) == 'best'
            for raw_ver in per_ver.keys()
        )
        if flagged_best and primary.get(member) is not None:
            raise BallotError(
                'active member {!r} quoted another version on best; discard its score before evaluating'.format(member)
            )

    present_major: list[dict[str, Any]] = []
    for member, flaw_list in raw_flaws['present'].items():
        if not isinstance(flaw_list, list):
            raise BallotError('present flaws for {!r} must be a list'.format(member))
        for flaw in flaw_list:
            if not isinstance(flaw, dict):
                continue
            raw_ver = flaw.get('version')
            if raw_ver is not None:
                ver = _canonical_version(_resolve_version_key(str(raw_ver), label_map), label_map)
                if ver != 'best':
                    continue
            raw_sev = flaw.get('severity')
            sev = raw_sev.strip().lower() if isinstance(raw_sev, str) else ''
            if sev not in ('major', 'minor'):
                raise BallotError(
                    'present flaw on best for {!r} must have severity major or minor, got {!r}'.format(member, raw_sev)
                )
            if sev == 'major':
                item = dict(flaw)
                item.setdefault('member', member)
                present_major.append(item)

    absent_major: list[dict[str, Any]] = []
    for member, flaw_list in raw_flaws['absent'].items():
        if not isinstance(flaw_list, list):
            raise BallotError('absent flaws for {!r} must be a list'.format(member))
        for flaw in flaw_list:
            if not isinstance(flaw, dict):
                continue
            raw_ver = flaw.get('version')
            if raw_ver is not None:
                ver = _canonical_version(_resolve_version_key(str(raw_ver), label_map), label_map)
                if ver != 'best':
                    continue
            raw_sev = flaw.get('severity')
            sev = raw_sev.strip().lower() if isinstance(raw_sev, str) else ''
            if sev != 'minor':
                item = dict(flaw)
                item.setdefault('member', member)
                absent_major.append(item)

    return present_major, absent_major


def _has_version_in_vote(
    version: str,
    label_map: dict[str, Any] | None,
    *votes: dict[str, dict[str, Decimal] | None] | None,
) -> bool:
    if label_map is not None and version in (label_map.get('versions') or {}):
        return True
    for vote_map in votes:
        if vote_map is None:
            continue
        for member_scores in vote_map.values():
            if member_scores is not None and version in member_scores:
                return True
    return False


def _serialize_vote_scores(
    vote_map: dict[str, dict[str, Decimal] | None],
    members: list[str],
) -> dict[str, dict[str, str] | None]:
    out: dict[str, dict[str, str] | None] = {}
    for member in members:
        member_scores = vote_map.get(member)
        if member_scores is None:
            out[member] = None
        else:
            out[member] = {ver: str(val) for ver, val in sorted(member_scores.items())}
    return out


def evaluate_vote(
    scores_raw: dict[str, Any],
    members: list[str],
    label_map: dict[str, Any] | None = None,
    kind: str = 'normal',
    confirm_raw: dict[str, Any] | None = None,
    already_trimmed: bool = False,
    parts: int = 1,
    target: Any = None,
    flaws_raw: Any = None,
    candidates: list[str] | None = None,
    references: list[str] | None = None,
) -> dict[str, Any]:
    if not members:
        raise BallotError('--members must list at least one member')
    if kind not in ('normal', 'trim', 'simplification', 'recheck', 'target', 'explore'):
        raise BallotError('unsupported kind: {!r}'.format(kind))
    explore_candidates, explore_refs = _validate_explore_args(candidates, references, kind)

    if kind == 'target':
        if target is None:
            raise BallotError('--target is required when --kind is target')
        if flaws_raw is None:
            raise BallotError('--flaws is required when --kind is target')
        if confirm_raw is not None:
            raise BallotError('--confirm-scores cannot be used with --kind target')
        target_dec = _to_raw_judge_score(target, '--target')
        primary, primary_missing = _normalize_scores(scores_raw, members, label_map, use_confirm=False)
        if _has_version_in_vote('start', label_map, primary):
            raise BallotError('target evaluation requires a start-free ballot')
        if _has_version_in_vote('new', label_map, primary):
            raise BallotError('target evaluation requires a standalone best ballot without new')

        required_set = {'best'}
        if label_map is not None:
            for v_name in (label_map.get('versions') or {}).keys():
                required_set.add(v_name)
        for member_scores in primary.values():
            if member_scores is not None:
                for v_name in member_scores.keys():
                    required_set.add(v_name)
        required = tuple(sorted(required_set))
        ref_versions = [v for v in required if v != 'best']
        primary_conclusive = not primary_missing and _vote_complete_for(primary, required)
        major_flaws, absent_major_flaws = _extract_target_check_quotes_flaws(flaws_raw, members, primary, label_map)

        below_target: dict[str, str] = {}
        not_above_refs: dict[str, list[str]] = {}
        blocking_reasons: list[str] = []

        if primary_conclusive:
            for member in members:
                best_score = primary[member]['best']
                if best_score < target_dec:
                    below_target[member] = str(best_score)
                failing_refs = [ref for ref in ref_versions if best_score <= primary[member][ref]]
                if failing_refs:
                    not_above_refs[member] = failing_refs
            if below_target:
                blocking_reasons.append('below_target')
            if not_above_refs:
                blocking_reasons.append('not_above_refs')
            if major_flaws:
                blocking_reasons.append('major_flaws_remaining')
            decision = 'stop' if not blocking_reasons else 'continue'
        else:
            blocking_reasons.append('inconclusive')
            if major_flaws:
                blocking_reasons.append('major_flaws_remaining')
            decision = 'inconclusive'

        return {
            'kind': 'target',
            'decision': decision,
            'stop': decision == 'stop',
            'conclusive': decision in ('stop', 'continue'),
            'primary_conclusive': primary_conclusive,
            'target': str(target_dec),
            'scores': _serialize_vote_scores(primary, members),
            'below_target': below_target,
            'not_above_refs': not_above_refs,
            'major_flaws_count': len(major_flaws),
            'major_flaws': major_flaws,
            'absent_major_flaws': absent_major_flaws,
            'blocking_reasons': blocking_reasons,
        }

    if target is not None:
        raise BallotError('--target is only valid with --kind target')
    if flaws_raw is not None:
        raise BallotError('--flaws is only valid with --kind target')

    primary, primary_missing = _normalize_scores(scores_raw, members, label_map, use_confirm=False)
    if _has_version_in_vote('start', label_map, primary):
        raise BallotError('start cannot appear in a round or recheck ballot')
    if kind == 'explore':
        _validate_explore_versions(explore_candidates, explore_refs, label_map, primary)
    observed_primary_refs = (
        {
            v_name
            for m_scores in primary.values()
            if m_scores is not None
            for v_name in m_scores.keys()
            if _is_default_ref_name(v_name)
        }
        if kind == 'explore' else set()
    )
    required_set = {'best'} | (
        set(explore_candidates) | set(explore_refs) | observed_primary_refs
        if kind == 'explore' else {'new'}
    )
    if label_map is not None:
        for v_name in (label_map.get('versions') or {}).keys():
            required_set.add(v_name)
    required = tuple(sorted(required_set))
    primary_conclusive = not primary_missing and _vote_complete_for(primary, required)

    confirm: dict[str, dict[str, Decimal] | None] | None = None
    confirm_conclusive: bool | None = None
    confirm_used = False
    deltas: dict[str, str] = {}
    candidate_deltas: dict[str, dict[str, str]] | None = {} if kind == 'explore' else None
    winner: str | None = None
    keep = False
    decision = 'inconclusive'

    if primary_conclusive:
        if kind == 'explore':
            candidate_deltas = {
                cand: {m: str(primary[m][cand] - primary[m]['best']) for m in members}
                for cand in explore_candidates
            }
            strong = [cand for cand in explore_candidates if _strong_gain(primary, cand)]
            favoring = [cand for cand in explore_candidates if _favors(primary, cand)]
            if strong:
                winner = _pick_winner(strong, primary, members)
                deltas = candidate_deltas[winner]
                keep = True
                decision = 'keep'
            elif favoring:
                if confirm_raw is None:
                    decision = 'needs_confirm'
                else:
                    confirm_used = True
                    confirm, confirm_missing = _normalize_scores(confirm_raw, members, label_map, use_confirm=True)
                    if _has_version_in_vote('start', label_map, confirm):
                        raise BallotError('start cannot appear in a round or recheck ballot')
                    _validate_explore_versions(explore_candidates, explore_refs, label_map, primary, confirm)
                    observed_confirm_refs = {
                        v_name
                        for m_scores in confirm.values()
                        if m_scores is not None
                        for v_name in m_scores.keys()
                        if _is_default_ref_name(v_name)
                    }
                    confirm_required = tuple(sorted(required_set | observed_confirm_refs))
                    confirm_conclusive = (
                        not confirm_missing
                        and _vote_complete_for(primary, confirm_required)
                        and _vote_complete_for(confirm, confirm_required)
                    )
                    if not confirm_conclusive:
                        decision = 'inconclusive'
                    else:
                        confirmed = [cand for cand in favoring if _favors(confirm, cand)]
                        if confirmed:
                            winner = _pick_winner(confirmed, confirm, members)
                            deltas = candidate_deltas[winner]
                            keep = True
                            decision = 'keep'
                        else:
                            decision = 'reject'
            else:
                decision = 'reject'
        else:
            deltas = {m: str(primary[m]['new'] - primary[m]['best']) for m in members}
            if kind == 'simplification':
                keep = all(primary[m]['new'] - primary[m]['best'] >= Decimal('-0.3') for m in members)
                decision = 'keep' if keep else 'reject'
            else:
                if not _favors(primary):
                    decision = 'reject'
                elif _strong_gain(primary):
                    keep = True
                    decision = 'keep'
                else:
                    if confirm_raw is None:
                        decision = 'needs_confirm'
                    else:
                        confirm_used = True
                        confirm, confirm_missing = _normalize_scores(confirm_raw, members, label_map, use_confirm=True)
                        if _has_version_in_vote('start', label_map, confirm):
                            raise BallotError('start cannot appear in a round or recheck ballot')
                        confirm_conclusive = not confirm_missing and _vote_complete_for(confirm, required)
                        if not confirm_conclusive:
                            decision = 'inconclusive'
                        elif _favors(confirm):
                            keep = True
                            decision = 'keep'
                        else:
                            decision = 'reject'

    conclusive = decision in ('keep', 'reject')
    trim_eligible = (
        kind == 'normal'
        and decision == 'reject'
        and conclusive
        and not already_trimmed
        and parts > 1
    )

    last_vote = confirm if (confirm_used and confirm is not None) else primary
    result: dict[str, Any] = {
        'kind': kind,
        'decision': decision,
        'keep': keep,
        'conclusive': conclusive,
        'primary_conclusive': primary_conclusive,
        'confirm_used': confirm_used,
        'confirm_conclusive': confirm_conclusive,
        'trim_eligible': trim_eligible,
        'deltas': deltas,
        'scores': _serialize_vote_scores(last_vote, members),
    }
    if kind == 'explore':
        result['winner'] = winner
        result['candidate_deltas'] = candidate_deltas
    return result


def _extract_major_new_flaws(raw_flaws: Any, label_map: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if isinstance(raw_flaws, list):
        return [
            f for f in raw_flaws
            if isinstance(f, dict) and str(f.get('severity', 'major')).lower() == 'major'
        ]
    if isinstance(raw_flaws, dict):
        collected: list[dict[str, Any]] = []
        for member, per_version in raw_flaws.items():
            if not isinstance(per_version, dict):
                continue
            for raw_ver, flaw_list in per_version.items():
                if not isinstance(flaw_list, list):
                    continue
                ver = _resolve_version_key(raw_ver, label_map)
                if ver != 'new':
                    continue
                for flaw in flaw_list:
                    if isinstance(flaw, dict) and str(flaw.get('severity', '')).lower() == 'major':
                        item = dict(flaw)
                        item.setdefault('member', member)
                        collected.append(item)
        return collected
    raise BallotError('flaws JSON must be a list or member->version mapping')


def trim_plan(
    raw_flaws: Any,
    best_path: Path,
    new_path: Path,
    part_paths: list[tuple[str, Path]],
    other_versions: list[tuple[str, Path]] | None = None,
    label_map: dict[str, Any] | None = None,
    filename: str | None = None,
) -> dict[str, Any]:
    if not part_paths:
        raise BallotError('at least one --part NAME=PATH is required')
    validated_filename = _validate_filename(filename) if filename is not None else None
    new_filename = _version_filename(label_map, 'new', validated_filename)
    best_filename = _version_filename(label_map, 'best', validated_filename) or new_filename

    major_flaws = _extract_major_new_flaws(raw_flaws, label_map=label_map)
    raw_new = _load_raw_text_files(new_path, single_filename=new_filename)
    raw_last_part = _load_raw_text_files(part_paths[-1][1], single_filename=new_filename)
    if raw_last_part != raw_new:
        return {
            'action': 'revert',
            'reason': 'final_part_mismatch',
            'remove_part': None,
            'introduced': [],
        }

    best_map = _load_text_files(best_path, single_filename=best_filename)
    new_map = {rel: tokenize_words(text) for rel, text in raw_new.items()}
    part_maps = [(name, _load_text_files(path, single_filename=new_filename)) for name, path in part_paths]
    extra_others = {
        name: _load_text_files(path, single_filename=_version_filename(label_map, name, validated_filename) or new_filename)
        for name, path in (other_versions or [])
    }

    introduced: list[dict[str, Any]] = []
    for index, flaw in enumerate(major_flaws):
        quote = flaw.get('quote') if isinstance(flaw.get('quote'), str) else ''
        flaw_file = flaw.get('file')
        q_tokens = tokenize_words(quote)
        if not q_tokens:
            continue
        in_new = _match_in_version(q_tokens, new_map, flaw_file, limit_file=True)
        if in_new == 'absent':
            continue
        if in_new == 'fuzzy':
            others_for_new = dict(extra_others, best=best_map)
            if any(_match_in_version(q_tokens, om, flaw_file, limit_file=True) == 'exact' for om in others_for_new.values()):
                continue
        in_best = _match_in_version(q_tokens, best_map, flaw_file, limit_file=True)
        if in_best == 'fuzzy':
            others_for_best = dict(extra_others, new=new_map)
            if any(_match_in_version(q_tokens, om, flaw_file, limit_file=True) == 'exact' for om in others_for_best.values()):
                in_best = 'absent'
        if in_best != 'absent':
            continue

        first_part: str | None = None
        for part_name, p_map in part_maps:
            status = _match_in_version(q_tokens, p_map, flaw_file, limit_file=True)
            if status == 'fuzzy':
                others_for_part = dict(extra_others, best=best_map, new=new_map)
                if any(_match_in_version(q_tokens, om, flaw_file, limit_file=True) == 'exact' for om in others_for_part.values()):
                    status = 'absent'
            if status != 'absent':
                first_part = part_name
                break
        introduced.append({
            'index': index,
            'member': flaw.get('member'),
            'file': flaw_file,
            'quote': quote,
            'first_part': first_part,
        })

    if not introduced:
        return {'action': 'revert', 'reason': 'no_introduced_flaws', 'remove_part': None, 'introduced': []}
    blamed = {item['first_part'] for item in introduced}
    if None in blamed:
        return {
            'action': 'revert',
            'reason': 'unattributed_flaw',
            'remove_part': None,
            'introduced': introduced,
        }
    if len(blamed) == 1:
        culprit = next(iter(blamed))
        return {
            'action': 'remove_part',
            'reason': 'single_part',
            'remove_part': culprit,
            'introduced': introduced,
        }
    return {
        'action': 'revert',
        'reason': 'multiple_parts',
        'remove_part': None,
        'parts_blamed': sorted(p for p in blamed if p is not None),
        'introduced': introduced,
    }


def _fmt_score(val: Any) -> str:
    if isinstance(val, dict):
        if not val:
            raise BallotError('empty multi-axis score in table')
        axis_pairs = [(k, _to_decimal(v, 'table score.{}'.format(k))) for k, v in val.items()]
        lowest = min(v for _, v in axis_pairs)
        detail = ', '.join('{} {:.1f}'.format(k, v) for k, v in axis_pairs)
        return '{:.1f} ({})'.format(lowest, detail)
    dec = _to_decimal(val, 'table score')
    return '{:.1f}'.format(dec)


def _fmt_version_score(
    member_scores: dict[str, Any],
    same_as: dict[str, str],
    name: str,
) -> str | None:
    if name in same_as and same_as[name]:
        return 'same as {}'.format(same_as[name])
    if name in member_scores and member_scores[name] is not None:
        return _fmt_score(member_scores[name])
    return None


def _fmt_vote_cell(vote: dict[str, Any], member: str, references: list[str]) -> str:
    scores = (vote.get('scores') or {}).get(member)
    if not isinstance(scores, dict) or not scores:
        return 'no score'
    same_as = vote.get('same_as') or {}
    kind = vote.get('kind')
    best_s = _fmt_version_score(scores, same_as, 'best')
    if kind == 'explore':
        candidates = list(vote.get('candidates') or [])
        if not candidates:
            reserved = {'best', 'start'} | set(references)
            candidates = sorted((set(scores.keys()) | set(same_as.keys())) - reserved)
        if best_s is None or not candidates:
            return 'no score'
        cand_parts: list[str] = []
        for cand in candidates:
            cand_s = _fmt_version_score(scores, same_as, cand)
            if cand_s is None:
                return 'no score'
            cand_parts.append('{} {}'.format(cand, cand_s))
        parts = ['explore {} vs best {}'.format(', '.join(cand_parts), best_s)]
    else:
        new_s = _fmt_version_score(scores, same_as, 'new')
        if new_s is not None and best_s is not None:
            parts = ['{} vs {}'.format(new_s, best_s)]
        elif best_s is not None:
            prefix = 'target' if kind == 'target' else 'best'
            parts = ['{} {}'.format(prefix, best_s)]
        else:
            return 'no score'
    for ref in references:
        ref_s = _fmt_version_score(scores, same_as, ref)
        if ref_s is not None:
            parts.append('{} {}'.format(ref, ref_s))
    text = ', '.join(parts)
    if kind == 'trim':
        text = 'trim ' + text
    elif kind == 'recheck':
        text = 'recheck ' + text
    return text


def format_table(data: dict[str, Any]) -> str:
    members: list[str] = list(data.get('members') or [])
    if not members:
        raise BallotError('table input requires non-empty "members"')
    references: list[str] = list(data.get('references') or [])
    baseline = data.get('baseline') or {}
    rounds: list[dict[str, Any]] = list(data.get('rounds') or [])

    headers = ['Row', 'Baseline'] + [
        str(r['label']) if r.get('label') else 'Round {}'.format(r.get('round', idx + 1))
        for idx, r in enumerate(rounds)
    ]
    rows: list[list[str]] = []

    for member in members:
        b_scores = (baseline.get('scores') or {}).get(member)
        b_same = baseline.get('same_as') or {}
        if not isinstance(b_scores, dict) or not b_scores:
            b_cell = 'no score'
        else:
            b_parts = []
            start_s = _fmt_version_score(b_scores, b_same, 'start')
            if start_s is not None:
                b_parts.append('start {}'.format(start_s))
            for ref in references:
                ref_s = _fmt_version_score(b_scores, b_same, ref)
                if ref_s is not None:
                    b_parts.append('{} {}'.format(ref, ref_s))
            b_cell = ', '.join(b_parts) if b_parts else 'no score'
        line = [member, b_cell]
        for rnd in rounds:
            votes = rnd.get('votes') or []
            if not votes:
                line.append('-')
            else:
                line.append(' / '.join(_fmt_vote_cell(v, member, references) for v in votes))
        rows.append(line)

    target_line = ['Targeted / trimmed', '-']
    for rnd in rounds:
        targeted = rnd.get('targeted') or []
        parts = [', '.join(str(t) for t in targeted)] if targeted else ['none']
        if rnd.get('trimmed_part'):
            parts.append('trimmed {}'.format(rnd['trimmed_part']))
        target_line.append('; '.join(parts))
    rows.append(target_line)

    lines = [
        '| ' + ' | '.join(headers) + ' |',
        '| ' + ' | '.join('---' for _ in headers) + ' |',
    ]
    for row in rows:
        lines.append('| ' + ' | '.join(cell.replace('|', '\\|') for cell in row) + ' |')
    return '\n'.join(lines) + '\n'


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest='command', required=True)

    cb = sub.add_parser('create-ballot', help='create randomized ballot directory (and optional confirm ballot)')
    cb.add_argument('--map', required=True, help='output JSON label map path outside ballot directories')
    cb.add_argument('--version', action='append', required=True, metavar='NAME=PATH',
                    help='named version file or directory; repeat per version')
    cb.add_argument('--confirm', action='store_true', help='also create a confirm ballot with independent labels')
    cb.add_argument('--tmp-root', help='parent directory for ballot directories (must be outside Git)')
    cb.add_argument('--filename', help='neutral basename for single-file versions (default: document.<ext>)')

    cq = sub.add_parser('check-quotes', help='verify judge flaw quotes and detect cross-version quoting')
    cq.add_argument('--flaws', required=True, help='JSON file (or -) mapping member -> version/label -> flaw list')
    cq.add_argument('--map', help='label map JSON from create-ballot')
    cq.add_argument('--text', action='append', default=[], metavar='NAME=PATH',
                    help='explicit text file or directory for a version (e.g. saved screen text)')
    cq.add_argument('--target-text', help='check all flaws against a non-ballot text path')
    cq.add_argument('--limit-file', action='store_true', help='limit each flaw to the screen or file it names')
    cq.add_argument('--visual', action='store_true', help='apply visual exact-match guard to cross-version check')
    cq.add_argument('--filename', help='basename used for single-file --text or --target-text inputs')

    ev = sub.add_parser('evaluate', help='evaluate pairwise keep/confirm/trim rules or target stop confirmation')
    ev.add_argument('--scores', required=True, help='primary vote scores JSON (or -)')
    ev.add_argument('--members', required=True, help='comma-separated member names')
    ev.add_argument('--map', help='label map JSON from create-ballot')
    ev.add_argument('--kind', default='normal', choices=('normal', 'trim', 'simplification', 'recheck', 'target', 'explore'))
    ev.add_argument('--confirm-scores', help='confirm vote scores JSON (pairwise and explore kinds only)')
    ev.add_argument('--already-trimmed', action='store_true', help='round already ran a trim')
    ev.add_argument('--parts', type=int, default=1, help='number of parts in the round bundle')
    ev.add_argument('--target', help='target score threshold (required for --kind target)')
    ev.add_argument('--flaws', help='verified flaws or check-quotes JSON (required for --kind target)')
    ev.add_argument('--candidates', help='comma-separated candidate version names (required for --kind explore)')
    ev.add_argument('--references', help='comma-separated reference version names for --kind explore')

    tp = sub.add_parser('trim-plan', help='attribute introduced major flaws to one bundle part or revert')
    tp.add_argument('--flaws', required=True, help='flaws JSON from the round last vote')
    tp.add_argument('--best', required=True, help='current best text directory or file')
    tp.add_argument('--new', required=True, help='new version text directory or file')
    tp.add_argument('--part', action='append', required=True, metavar='NAME=PATH',
                    help='ordered post-part text directory or file; repeat per part')
    tp.add_argument('--other-version', action='append', default=[], metavar='NAME=PATH',
                    help='other ballot version text for cross-version exact-match guard')
    tp.add_argument('--map', help='label map JSON for resolving label keys and single-file filename')
    tp.add_argument('--filename', help='neutral basename for single-file inputs')

    ft = sub.add_parser('format-table', help='render Markdown score table for PR reports')
    ft.add_argument('--input', required=True, help='JSON run history file (or -)')
    return root


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == 'create-ballot':
            result = create_ballot(
                versions=_parse_kv(args.version, '--version'),
                map_path=Path(args.map),
                confirm=args.confirm,
                tmp_root=Path(args.tmp_root) if args.tmp_root else None,
                filename=args.filename,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == 'check-quotes':
            flaws = _read_json(args.flaws)
            if not isinstance(flaws, dict):
                raise BallotError('--flaws must contain a JSON object')
            label_map = _read_json(args.map) if args.map else None
            result = check_quotes(
                flaws_by_member=flaws,
                label_map=label_map,
                explicit_texts=_parse_kv(args.text, '--text'),
                target_text=Path(args.target_text).expanduser().resolve() if args.target_text else None,
                limit_file=args.limit_file,
                visual=args.visual,
                filename=args.filename,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == 'evaluate':
            scores = _read_json(args.scores)
            confirm_scores = _read_json(args.confirm_scores) if args.confirm_scores else None
            flaws = _read_json(args.flaws) if args.flaws else None
            label_map = _read_json(args.map) if args.map else None
            members = [m.strip() for m in args.members.split(',') if m.strip()]
            candidates = (
                [c.strip() for c in args.candidates.split(',') if c.strip()]
                if args.candidates is not None else None
            )
            references = (
                [r.strip() for r in args.references.split(',') if r.strip()]
                if args.references is not None else None
            )
            result = evaluate_vote(
                scores_raw=scores,
                members=members,
                label_map=label_map,
                kind=args.kind,
                confirm_raw=confirm_scores,
                already_trimmed=args.already_trimmed,
                parts=args.parts,
                target=args.target,
                flaws_raw=flaws,
                candidates=candidates,
                references=references,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == 'trim-plan':
            flaws = _read_json(args.flaws)
            label_map = _read_json(args.map) if args.map else None
            result = trim_plan(
                raw_flaws=flaws,
                best_path=Path(args.best).expanduser().resolve(),
                new_path=Path(args.new).expanduser().resolve(),
                part_paths=_parse_kv(args.part, '--part'),
                other_versions=_parse_kv(args.other_version, '--other-version'),
                label_map=label_map,
                filename=args.filename,
            )
            print(json.dumps(result, indent=2))
            return 0
        if args.command == 'format-table':
            data = _read_json(args.input)
            if not isinstance(data, dict):
                raise BallotError('--input must contain a JSON object')
            sys.stdout.write(format_table(data))
            return 0
    except (BallotError, OSError) as error:
        print('ballot.py: {}'.format(error), file=sys.stderr)
        return 1
    return 1


if __name__ == '__main__':
    sys.exit(main())
