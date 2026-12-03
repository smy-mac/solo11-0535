import json
from pathlib import Path

from . import drive
from .model import Invalid

CASES = ('cross-layer', 'refusal', 'evidence', 'hammer-bench', 'soil-bench', 'joint-bench')
FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'


def run_demo(store, case):
    cases = CASES if case == 'all' else (case,)
    seeds = json.loads((FIXTURES / 'seeds.json').read_text(encoding='utf-8'))
    actions = json.loads((FIXTURES / 'actions.json').read_text(encoding='utf-8'))
    store.init()
    selected = {item['scenario_id'] for name in cases for item in actions[name]}
    store.seed([setup for setup in seeds if setup['scenario_id'] in selected])
    reports = {}
    for name in cases:
        reports[name] = []
        sequences = {}
        for step in actions[name]:
            command = step['command']
            event = {key: value for key, value in step.items() if key not in ('command', 'expect', 'at')}
            if command in drive.COMMANDS:
                code, result = store.submit(command, event)
                if code != step['expect']:
                    raise Invalid(f"DEMO_UNEXPECTED_RESULT:{event['request_id']}")
                sequences[event['scenario_id']] = result['sequence']
            else:
                code = 0
                key = step['scenario_id']
                result = store.query(key, 'joint', sequence=sequences.get(key, 0),
                                     at=step.get('at'), assess=True)
            reports[name].append(dict(command=command, code=code, response=result))
    return dict(status='DEMONSTRATED', cases=reports)
