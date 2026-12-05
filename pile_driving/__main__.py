import argparse
import json
import sqlite3
import sys
from pathlib import Path

from .demo import CASES, run_demo
from .drive import COMMANDS, POLICIES
from .model import Invalid, identifier, minute, number
from .storage import Store, dump


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Invalid(message)


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Invalid('DUPLICATE_FIELD')
    return result


def read(path):
    text = sys.stdin.read() if path == '-' else Path(path).read_text(encoding='utf-8')
    return json.loads(text, object_pairs_hook=unique_fields)


def parser():
    root = Parser(description='击进簿 · 离线合成教学演练')
    root.add_argument('--db', required=True)
    commands = root.add_subparsers(dest='group', required=True)
    commands.add_parser('init')
    commands.add_parser('seed').add_argument('--file', required=True)
    commands.add_parser('demo').add_argument('--case', choices=('all', *CASES), default='all')
    commands.add_parser('audit').add_argument('--scenario', required=True)
    for group in ('hammer', 'soil', 'joint', 'drive'):
        actions = commands.add_parser(group).add_subparsers(dest='action', required=True)
        for name in COMMANDS:
            owner, action = name.split('.')
            if owner == group:
                actions.add_parser(action).add_argument('--file', required=True, help='JSON 请求文件，- 表示标准输入')
        for action in (('show', 'assess') if group == 'joint' else ('show',)):
            target = actions.add_parser(action)
            target.add_argument('--scenario', required=True)
            target.add_argument('--sequence')
            if action == 'assess':
                target.add_argument('--at')
    reconcile = commands.add_parser('reconcile').add_subparsers(dest='action', required=True)
    query = reconcile.add_parser('query')
    query.add_argument('--scenario', required=True)
    query.add_argument('--sequence')
    query.add_argument('--policy', choices=POLICIES)
    forecast = reconcile.add_parser('forecast')
    forecast.add_argument('--file', required=True, help='JSON 预测文件，- 表示标准输入')
    return root


def main(argv=None):
    code = 0
    try:
        args = parser().parse_args(argv)
        with Store(args.db) as store:
            if args.group == 'init':
                store.init()
                result = {'status': 'INITIALIZED'}
            elif args.group == 'seed':
                result = {'status': 'SEEDED', 'scenarios': store.seed(read(args.file))}
            elif args.group == 'demo':
                result = run_demo(store, args.case)
            elif args.group == 'audit':
                result = store.audit(identifier(args.scenario))
                code = 0 if result['status'] == 'OK' else 2
            elif args.group == 'reconcile':
                if args.action == 'query':
                    sequence = number(args.sequence, high=2**63-1, integer=True) if args.sequence is not None else None
                    result = store.query(identifier(args.scenario), 'reconcile', sequence, policy=args.policy)
                else:
                    payload = read(args.file)
                    code, result = store.submit('drive.update', payload)
            elif args.action in ('show', 'assess'):
                sequence = number(args.sequence, high=2**63-1, integer=True) if args.sequence is not None else None
                at = getattr(args, 'at', None)
                result = store.query(identifier(args.scenario), args.group, sequence,
                                     minute(at) if at is not None else None, args.action == 'assess')
            else:
                code, result = store.submit(f'{args.group}.{args.action}', read(args.file))
    except (Invalid, ValueError, UnicodeError, FileNotFoundError) as error:
        code, result = 3, dict(status='INVALID', reason=str(error))
    except (sqlite3.Error, OSError) as error:
        code, result = 4, dict(status='STORAGE_FAILURE', reason=str(error))
    print(dump(result))
    return code


if __name__ == '__main__':
    sys.exit(main())
