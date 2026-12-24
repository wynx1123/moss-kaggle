"""Tests for lossless prefix-cache stabilization and structural diff diagnostics."""
from __future__ import annotations

from panel.prompt_cache import PrefixCacheStabilizer


SYS_BASE = (
    "You are an autonomous coding agent working in a repository.\n"
    "Follow all engineering conventions, run tests after edits, and keep diffs minimal.\n"
    "Always inspect files before editing and explain root causes clearly.\n"
)

TOOLS_FULL = [
    {
        'type': 'function',
        'function': {
            'name': 'bash',
            'description': 'Execute a shell command',
            'parameters': {
                'type': 'object',
                'properties': {'command': {'type': 'string'}},
                'required': ['command'],
            },
        },
    },
    {
        'type': 'function',
        'function': {
            'name': 'windows_desktop',
            'description': 'Control Windows desktop UI',
            'parameters': {
                'type': 'object',
                'properties': {'action': {'type': 'string'}},
                'required': ['action'],
            },
        },
    },
]


def test_stabilizes_volatile_system_timestamp_and_replays_injected_notes_across_turns():
    stab = PrefixCacheStabilizer()
    t1_in = {
        'model': 'qwen4-35b',
        'tools': TOOLS_FULL,
        'messages': [
            {'role': 'system', 'content': SYS_BASE + 'Current time: 2026-12-20 18:10:00'},
            {'role': 'user', 'content': 'Inspect repo layout.'},
        ],
    }
    t1_out, d1 = stab.prepare(t1_in)
    assert not d1['matched_session']

    # Turn 2: system timestamp changes AND windows_desktop tool is dynamically removed!
    t2_in = {
        'model': 'qwen4-35b',
        'tools': [TOOLS_FULL[0]],
        'messages': [
            {'role': 'system', 'content': SYS_BASE + 'Current time: 2026-12-20 18:11:30'},
            {'role': 'user', 'content': 'Inspect repo layout.'},
            {'role': 'assistant', 'content': 'Running ls.', 'reasoning_content': 'check files first'},
            {'role': 'user', 'content': 'Now run tests.'},
        ],
    }
    t2_out, d2 = stab.prepare(t2_in)
    assert d2['matched_session'] is True
    assert t2_out['messages'][0]['content'] == t1_out['messages'][0]['content']
    assert len(t2_out['tools']) == 2
    assert '18:11:30' in t2_out['messages'][-1]['content']
    assert 'windows_desktop' in t2_out['messages'][-1]['content']
    assert any(s.startswith('system(') for s in d2['stabilized'])
    assert any(s.startswith('tools_kept(') for s in d2['stabilized'])

    # Turn 3: client sends its own history (without proxy's injected notes AND stripped reasoning_content)
    t3_in = {
        'model': 'qwen4-35b',
        'tools': [TOOLS_FULL[0]],
        'messages': [
            {'role': 'system', 'content': SYS_BASE + 'Current time: 2026-12-20 18:12:45'},
            {'role': 'user', 'content': 'Inspect repo layout.'},
            {'role': 'assistant', 'content': 'Running ls.'},  # reasoning_content stripped!
            {'role': 'user', 'content': 'Now run tests.'},    # client lacks Turn 2 proxy note!
            {'role': 'assistant', 'content': 'Tests passed.'},
            {'role': 'user', 'content': 'Great, commit it.'},
        ],
    }
    t3_out, d3 = stab.prepare(t3_in)
    # Entire prefix [0..3] + tools must be 100% byte-identical to Turn 2!
    assert t3_out['tools'] == t2_out['tools']
    assert t3_out['messages'][:4] == t2_out['messages'][:4]
    assert '18:12:45' in t3_out['messages'][-1]['content']
    assert any(s.startswith('replayed_notes(') for s in d3['stabilized'])


def test_tool_addition_updates_anchor_instead_of_hiding_new_tool():
    stab = PrefixCacheStabilizer()
    t1 = {
        'model': 'qwen4-35b',
        'tools': [TOOLS_FULL[0]],
        'messages': [
            {'role': 'system', 'content': SYS_BASE},
            {'role': 'user', 'content': 'Start task'},
        ],
    }
    stab.prepare(t1)
    t2 = {
        'model': 'qwen4-35b',
        'tools': TOOLS_FULL,  # New tool added!
        'messages': [
            {'role': 'system', 'content': SYS_BASE},
            {'role': 'user', 'content': 'Start task'},
            {'role': 'assistant', 'content': 'Need desktop'},
            {'role': 'user', 'content': 'Granted'},
        ],
    }
    t2_out, d2 = stab.prepare(t2)
    assert len(t2_out['tools']) == 2
    assert d2['tools_added'] == ['windows_desktop']
    assert not any(s.startswith('tools_kept') for s in d2['stabilized'])


def test_user_edit_or_compaction_never_restores_stale_messages():
    stab = PrefixCacheStabilizer()
    base_msgs = [
        {'role': 'system', 'content': SYS_BASE},
        {'role': 'user', 'content': 'First question'},
        {'role': 'assistant', 'content': 'Answer 1'},
        {'role': 'user', 'content': 'Second question'},
    ]
    stab.prepare({'model': 'qwen4-35b', 'messages': base_msgs})
    # User edits msg[3] and resends (len == prev_len, NOT growing!)
    edited = base_msgs[:3] + [{'role': 'user', 'content': 'Edited second question'}]
    out, diag = stab.prepare({'model': 'qwen4-35b', 'messages': edited})
    assert out['messages'][3]['content'] == 'Edited second question'
    assert not diag['stabilized']


def test_different_system_prompt_is_treated_as_new_session():
    stab = PrefixCacheStabilizer()
    stab.prepare({
        'model': 'qwen4-35b',
        'messages': [
            {'role': 'system', 'content': SYS_BASE},
            {'role': 'user', 'content': 'Hello A'},
        ],
    })
    completely_different_sys = 'You are a poetic translator specializing in classical French literature. ' * 4
    out, diag = stab.prepare({
        'model': 'qwen4-35b',
        'messages': [
            {'role': 'system', 'content': completely_different_sys},
            {'role': 'user', 'content': 'Hello B'},
            {'role': 'assistant', 'content': 'Bonjour'},
            {'role': 'user', 'content': 'Translate this'},
        ],
    })
    assert diag['matched_session'] is False
    assert out['messages'][0]['content'] == completely_different_sys


def test_long_two_line_system_prompt_uses_char_weighted_change_ratio():
    stab = PrefixCacheStabilizer()
    long_line = 'Follow all workspace coding conventions carefully. ' * 80
    t1 = {
        'model': 'qwen4-35b',
        'messages': [
            {'role': 'system', 'content': long_line + '\nTime: 19:00:00'},
            {'role': 'user', 'content': 'Hi'},
        ],
    }
    t1_out, _ = stab.prepare(t1)
    t2 = {
        'model': 'qwen4-35b',
        'messages': [
            {'role': 'system', 'content': long_line + '\nTime: 19:01:00'},
            {'role': 'user', 'content': 'Hi'},
            {'role': 'assistant', 'content': 'Hello'},
            {'role': 'user', 'content': 'Next'},
        ],
    }
    t2_out, d2 = stab.prepare(t2)
    assert t2_out['messages'][0]['content'] == t1_out['messages'][0]['content']
    assert '19:01:00' in t2_out['messages'][-1]['content']
    assert any(s.startswith('system(') for s in d2['stabilized'])
