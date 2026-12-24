"""Prefix-cache stabilization and structural diff diagnostics for OpenAI chat proxies.

Hybrid / recurrent LLMs (e.g. Qwen3.5 GDN, Qwen4) and llama.cpp prefix caching require
token 0..N to stay byte-identical across consecutive agent turns. Coding harnesses often
invalidate 100% of the KV cache (cached_tokens=0) by:
  1. Injecting volatile timestamps, step counters, or status blocks into messages[0] (system).
  2. Dynamically removing unused tools from the `tools` array (rendered inside system prompt).
  3. Emitting non-deterministic JSON key order in tool schemas.
  4. Stripping `reasoning_content` or slightly mutating earlier messages on subsequent turns.

This module stabilizes those cache-breaking mutations losslessly by anchoring the immutable
prefix (tools + system + prior messages) per active conversation while forwarding any volatile
system/tool deltas into the latest user/tool turn, and emits privacy-safe structural diagnostics.
"""
from __future__ import annotations

from collections import OrderedDict
import copy
import difflib
import hashlib
import json
import re
import threading


_MAX_SESSIONS = 16
_MAX_SYSTEM_DIFF_RATIO = 0.25
_MAX_DELTA_CHARS = 8000
_MAX_RESTORE_DELTA_CHARS = 4000
_MIN_MATCH_SYSTEM_CHARS = 80
_SYSTEM_ROLES = ('system', 'developer')


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8', errors='replace')).hexdigest()[:16]


def _canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def canonicalize_tools(tools):
    """Return a deep copy of `tools` with deterministically sorted object keys."""
    if not isinstance(tools, list):
        return tools
    try:
        return json.loads(_canonical_json(tools))
    except (TypeError, ValueError):
        return copy.deepcopy(tools)


def _tool_names(tools) -> list[str]:
    if not isinstance(tools, list):
        return []
    names = []
    for item in tools:
        if isinstance(item, dict):
            fn = item.get('function')
            if isinstance(fn, dict) and isinstance(fn.get('name'), str):
                names.append(fn['name'])
            elif isinstance(item.get('name'), str):
                names.append(item['name'])
    return names


def _content_text(msg: dict) -> str | None:
    content = msg.get('content')
    return content if isinstance(content, str) else None


def _msg_sig(msg: dict) -> str:
    return _sha(_canonical_json(msg))


def _first_char_diff(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    for i in range(limit):
        if a[i] != b[i]:
            return i
    return limit if len(a) != len(b) else -1


def _extract_system_delta(anchor: str, current: str) -> tuple[bool, str, float]:
    """Compare anchor system prompt vs current system prompt.

    Returns (stabilizable, delta_text, change_ratio).
    Only returns stabilizable=True when the two prompts are clearly the same session
    (high line similarity) and only a bounded volatile section changed.
    """
    if anchor == current:
        return False, '', 0.0
    if len(anchor) < _MIN_MATCH_SYSTEM_CHARS or len(current) < _MIN_MATCH_SYSTEM_CHARS:
        return False, '', 1.0
    anchor_lines = anchor.splitlines()
    current_lines = current.splitlines()
    matcher = difflib.SequenceMatcher(None, anchor_lines, current_lines, autojunk=False)
    matching_chars = sum(
        sum(len(line) + 1 for line in anchor_lines[i1:i2])
        for tag, i1, i2, j1, j2 in matcher.get_opcodes()
        if tag == 'equal'
    )
    total_chars = max(len(anchor), len(current), 1)
    change_ratio = max(0.0, 1.0 - (matching_chars / total_chars))
    if change_ratio > _MAX_SYSTEM_DIFF_RATIO:
        return False, '', change_ratio

    added_chunks: list[str] = []
    removed_count = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ('replace', 'insert'):
            chunk = '\n'.join(current_lines[j1:j2]).strip()
            if chunk:
                added_chunks.append(chunk)
        if tag in ('replace', 'delete'):
            removed_count += (i2 - i1)

    delta = '\n'.join(added_chunks).strip()
    if len(delta) > _MAX_DELTA_CHARS:
        return False, '', change_ratio
    if not delta and removed_count > 0:
        return True, '', change_ratio
    return True, delta, change_ratio


def _append_turn_note(messages: list[dict], note: str) -> bool:
    """Append a dynamic context update note to the latest user/tool message."""
    if not note or not messages:
        return False
    for idx in range(len(messages) - 1, 0, -1):
        role = messages[idx].get('role')
        if role not in ('user', 'tool'):
            continue
        content = messages[idx].get('content')
        if isinstance(content, str):
            sep = '\n\n' if content and not content.endswith('\n') else '\n'
            messages[idx] = {**messages[idx], 'content': content + sep + note}
            return True
        if isinstance(content, list):
            messages[idx] = {**messages[idx], 'content': list(content) + [{'type': 'text', 'text': '\n' + note}]}
            return True
    return False


def _diff_category(a: str, b: str, offset: int) -> str:
    """Classify the changed span without exposing private text."""
    snippet_a = a[max(0, offset - 16):offset + 48]
    snippet_b = b[max(0, offset - 16):offset + 48]
    joined = snippet_a + ' ' + snippet_b
    if re.search(r'\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}:\d{2}(?::\d{2})?', joined):
        return 'timestamp'
    if '<' in joined and '>' in joined:
        return 'xml_block'
    if re.search(r'\d+', snippet_a) and re.search(r'\d+', snippet_b):
        return 'number_or_counter'
    return 'text_edit'


class PrefixCacheStabilizer:
    """Thread-safe per-session prefix anchor and structural cache-miss diagnoser."""

    def __init__(self, *, max_sessions: int = _MAX_SESSIONS):
        self._lock = threading.Lock()
        self._max_sessions = max_sessions
        self._sessions: OrderedDict[str, dict] = OrderedDict()

    def _find_session(self, model: str, messages: list[dict]) -> tuple[str | None, dict | None]:
        """Match an incoming request to an active session anchor."""
        if not messages:
            return None, None
        first_non_sys = next((m for m in messages if m.get('role') not in _SYSTEM_ROLES), None)
        first_non_sys_sig = _msg_sig(first_non_sys) if first_non_sys is not None else ''
        sys_text = _content_text(messages[0]) if messages[0].get('role') in _SYSTEM_ROLES else None
        sys_sig = _sha(sys_text) if sys_text is not None else ''

        # 1. Exact match on (model, first_non_sys_sig) — strongest conversation anchor.
        if first_non_sys_sig:
            for key, sess in reversed(self._sessions.items()):
                if sess['model'] == model and sess['first_non_sys_sig'] == first_non_sys_sig:
                    return key, sess

        # 2. Fallback: exact match on system prompt hash when conversation is growing.
        if sys_sig:
            for key, sess in reversed(self._sessions.items()):
                if sess['model'] == model and sess['sys_sig'] == sys_sig and len(messages) > sess['msg_count']:
                    return key, sess

        # 3. Fallback: high-similarity system prompt when conversation is strictly growing.
        if sys_text is not None and len(sys_text) >= _MIN_MATCH_SYSTEM_CHARS:
            for key, sess in reversed(self._sessions.items()):
                if sess['model'] != model or not sess['sys_text']:
                    continue
                if len(messages) <= sess['msg_count']:
                    continue
                lo, hi = min(len(sys_text), len(sess['sys_text'])), max(len(sys_text), len(sess['sys_text']))
                if lo / hi < 0.70:
                    continue
                ok, _, _ = _extract_system_delta(sess['sys_text'], sys_text)
                if ok:
                    return key, sess
        return None, None

    def _session_key(self, model: str, messages: list[dict]) -> str:
        first_non_sys = next((m for m in messages if m.get('role') not in _SYSTEM_ROLES), None)
        anchor = _msg_sig(first_non_sys) if first_non_sys is not None else _msg_sig(messages[0])
        return f'{model}:{anchor}'

    def _store_session(self, key: str, model: str, raw_messages: list[dict], sent_messages: list[dict], tools):
        sys_text = _content_text(sent_messages[0]) if sent_messages and sent_messages[0].get('role') in _SYSTEM_ROLES else ''
        first_non_sys = next((m for m in raw_messages if m.get('role') not in _SYSTEM_ROLES), None)
        entry = {
            'model': model,
            'sys_text': sys_text or '',
            'sys_sig': _sha(sys_text) if sys_text else '',
            'first_non_sys_sig': _msg_sig(first_non_sys) if first_non_sys is not None else '',
            'tools': copy.deepcopy(tools) if tools is not None else None,
            'tools_sig': _sha(_canonical_json(tools)) if tools is not None else '',
            'tool_names': _tool_names(tools),
            'messages': copy.deepcopy(sent_messages),
            'msg_sigs': [_msg_sig(m) for m in sent_messages],
            'raw_msg_sigs': [_msg_sig(m) for m in raw_messages],
            'msg_count': len(sent_messages),
        }
        self._sessions[key] = entry
        self._sessions.move_to_end(key)
        while len(self._sessions) > self._max_sessions:
            self._sessions.popitem(last=False)

    def prepare(self, forwarded: dict, *, enabled: bool = True) -> tuple[dict, dict]:
        """Inspect and optionally stabilize `forwarded` chat payload for maximal KV cache reuse.

        Returns (updated_forwarded, diag_dict). Never mutates caller's nested objects in place.
        """
        out = dict(forwarded)
        raw_messages = [dict(m) for m in (out.get('messages') or [])]
        messages = [dict(m) for m in raw_messages]
        out['messages'] = messages
        tools = canonicalize_tools(out.get('tools')) if 'tools' in out else None
        if 'tools' in out:
            out['tools'] = tools
        model = str(out.get('model') or '')

        diag: dict = {
            'matched_session': False,
            'stabilized': [],
            'tools_changed': False,
            'first_diff': None,
        }
        if not messages:
            return out, diag

        with self._lock:
            sess_key, sess = self._find_session(model, raw_messages)
            if sess is None:
                key = self._session_key(model, raw_messages)
                self._store_session(key, model, raw_messages, messages, tools)
                return out, diag

            diag['matched_session'] = True
            diag['prev_msgs'] = sess['msg_count']
            diag['cur_msgs'] = len(messages)
            growing = len(messages) > sess['msg_count']
            notes: list[str] = []

            # 1. Tools stability check & subset-removal stabilization
            cur_tools_sig = _sha(_canonical_json(tools)) if tools is not None else ''
            if cur_tools_sig != sess['tools_sig']:
                prev_names = sess['tool_names']
                cur_names = _tool_names(tools)
                removed = [n for n in prev_names if n not in cur_names]
                added = [n for n in cur_names if n not in prev_names]
                diag['tools_changed'] = True
                diag['tools_removed'] = removed[:10]
                diag['tools_added'] = added[:10]
                if enabled and growing and sess['tools'] is not None and tools is not None and not added and removed:
                    out['tools'] = copy.deepcopy(sess['tools'])
                    tools = out['tools']
                    diag['stabilized'].append(f'tools_kept(-{len(removed)})')
                    notes.append('[工具可用性更新] 以下工具本轮已停用，请勿再调用：' + ', '.join(removed))
                elif enabled and growing and sess['tools'] is not None and tools is not None and not added and not removed:
                    out['tools'] = copy.deepcopy(sess['tools'])
                    tools = out['tools']
                    diag['stabilized'].append('tools_order')

            # 2. System prompt (messages[0]) stability check & lossless delta forwarding
            if messages[0].get('role') in _SYSTEM_ROLES and sess['sys_text']:
                cur_sys = _content_text(messages[0])
                if cur_sys is not None and cur_sys != sess['sys_text']:
                    offset = _first_char_diff(sess['sys_text'], cur_sys)
                    cat = _diff_category(sess['sys_text'], cur_sys, offset)
                    diag['sys_diff'] = f'char[{offset}/{len(sess["sys_text"])}->{len(cur_sys)}]({cat})'
                    if enabled and growing:
                        ok, delta, change_ratio = _extract_system_delta(sess['sys_text'], cur_sys)
                        if ok:
                            messages[0] = {**messages[0], 'content': sess['sys_text']}
                            diag['stabilized'].append(f'system({cat},{change_ratio:.0%})')
                            if delta:
                                notes.append('[系统上下文增量更新]\n' + delta)

            # 3. Historical messages (1 .. prev_count - 1) stability check
            prev_msgs = sess['messages']
            prev_sigs = sess['msg_sigs']
            prev_raw_sigs = sess.get('raw_msg_sigs') or prev_sigs
            compare_limit = min(len(messages), len(prev_msgs))
            first_diff = None
            restored_indices: list[int] = []
            replayed_notes = 0
            for idx in range(1, compare_limit):
                cur_m = messages[idx]
                prev_m = prev_msgs[idx]
                cur_sig = _msg_sig(cur_m)
                if cur_sig == prev_sigs[idx]:
                    continue
                # Exact match against previously stabilized raw input (e.g., proxy appended a note on prior turn).
                if enabled and growing and cur_sig == prev_raw_sigs[idx]:
                    messages[idx] = copy.deepcopy(prev_m)
                    replayed_notes += 1
                    continue

                if first_diff is None:
                    a_txt = _content_text(prev_m) or ''
                    b_txt = _content_text(cur_m) or ''
                    off = _first_char_diff(a_txt, b_txt)
                    reason = 'field_diff'
                    if prev_m.get('role') != cur_m.get('role'):
                        reason = f'role:{prev_m.get("role")}->{cur_m.get("role")}'
                    elif (prev_m.get('reasoning_content') and not cur_m.get('reasoning_content')
                          and prev_m.get('content') == cur_m.get('content')
                          and prev_m.get('tool_calls') == cur_m.get('tool_calls')):
                        reason = 'reasoning_stripped'
                    elif off >= 0:
                        reason = f'char[{off}/{len(a_txt)}->{len(b_txt)}]({_diff_category(a_txt, b_txt, off)})'
                    first_diff = f'msg[{idx}]({cur_m.get("role")}):{reason}'

                if not (enabled and growing):
                    continue
                if prev_m.get('role') != cur_m.get('role'):
                    break
                if (cur_m.get('role') == 'assistant'
                        and prev_m.get('content') == cur_m.get('content')
                        and prev_m.get('tool_calls') == cur_m.get('tool_calls')
                        and prev_m.get('reasoning_content')
                        and not cur_m.get('reasoning_content')):
                    messages[idx] = copy.deepcopy(prev_m)
                    restored_indices.append(idx)
                    continue
                a_txt = _content_text(prev_m)
                b_txt = _content_text(cur_m)
                if (a_txt is not None and b_txt is not None
                        and prev_m.get('tool_call_id') == cur_m.get('tool_call_id')
                        and prev_m.get('tool_calls') == cur_m.get('tool_calls')
                        and abs(len(a_txt) - len(b_txt)) <= _MAX_RESTORE_DELTA_CHARS):
                    ok, delta, _ = _extract_system_delta(a_txt, b_txt)
                    if ok:
                        messages[idx] = copy.deepcopy(prev_m)
                        restored_indices.append(idx)
                        if delta and cur_m.get('role') == 'user':
                            notes.append(f'[历史消息补充]\n{delta}')
                        continue
                break

            if replayed_notes:
                diag['stabilized'].append(f'replayed_notes({replayed_notes})')
            if restored_indices:
                diag['stabilized'].append(f'hist_msgs({len(restored_indices)})')
            if first_diff:
                diag['first_diff'] = first_diff

            # 4. Append any lossless dynamic update notes to the latest user/tool turn
            if notes:
                combined = '\n\n'.join(notes)
                if not _append_turn_note(messages, combined):
                    out = dict(forwarded)
                    if 'tools' in out:
                        out['tools'] = canonicalize_tools(out['tools'])
                    messages = [dict(m) for m in raw_messages]
                    out['messages'] = messages
                    diag['stabilized'] = ['fallback_no_target_turn']

            self._store_session(sess_key, model, raw_messages, out['messages'], out.get('tools'))
            return out, diag
