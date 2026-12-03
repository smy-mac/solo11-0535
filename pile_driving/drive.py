from fractions import Fraction
from . import hammer, soil, joint
from .model import Invalid, fields, identifier, minute, number

UNITS = dict(depth='mm', compression='mm', penetration='mm', energy='J', resistance='N',
             stiffness='J/mm', time='min', stress='MPa', damage='teaching MPa-equivalent',
             load='N', settlement='mm', q='N/mm', recovery_rate='N/min', stress_factor='MPa/J')

COMMANDS = {
    'hammer.hit': 'Eset W source_id', 'hammer.replace': 'generation new_id',
    'soil.advance': 'B source_id', 'soil.retry': 'B source_id generation',
    'soil.wait': 'generation from_minute', 'joint.impact': 'B Er source_id',
    'joint.replace': 'generation new_id inspection',
    'joint.sample': 'reading_id sample_minute F generation Ptest s previous_id',
    'drive.hit': 'Eset', 'drive.retry': 'Eset generation',
}


def seed(raw):
    if not isinstance(raw, dict) or raw.get('mode') not in ('hammer', 'soil', 'joint', 'drive'):
        raise Invalid('INVALID_MODE')
    mode = raw['mode']
    names = 'scenario_id mode source_id minute'
    if mode in ('hammer', 'drive'):
        names += ' hammer pad_id'
    if mode in ('soil', 'drive'):
        names += ' soil layers z'
    if mode in ('joint', 'drive'):
        names += ' joint joint_id pile_id'
    if mode == 'joint' and ('layers' in raw or 'z' in raw):
        names += ' layers z'
    fields(raw, names)
    result = dict(mode=mode, minute=minute(raw['minute']))
    for key in ('scenario_id', 'source_id', 'pad_id', 'joint_id', 'pile_id'):
        if key in raw:
            result[key] = identifier(raw[key])
    for name, module in (('hammer', hammer), ('soil', soil), ('joint', joint)):
        if name in raw:
            result[name] = module.configuration(raw[name])
    if 'layers' in raw:
        result['layers'] = soil.profile(raw['layers'])
        result['z'] = number(raw['z'], high=result['layers'][-1]['bottom'], integer=True)
    return result


def initialize(state, setup):
    for name in ('hammer', 'soil', 'joint'):
        if name in setup:
            state.put(name+'_config', 'config', setup[name])
    for layer in setup.get('layers', []):
        state.put('layers', layer['id'], layer)
        if 'soil' in setup:
            state.put('layer_state', layer['id'], {'a': 0})
    if 'soil' in setup:
        depth, end = setup['z'], setup['layers'][-1]['bottom']
        state.put('soil_state', 'current', dict(z=depth, D=end, c=0, generation=0, rest=0,
                                                hold_minute=None, status='END' if depth == end else 'RUN'))
    if 'hammer' in setup:
        state.put('pads', setup['pad_id'], dict(id=setup['pad_id'], config_id=setup['hammer']['id'],
                                               generation=1, w=0, status='READY'))
    if 'joint' in setup:
        state.put('joints', setup['joint_id'], dict(id=setup['joint_id'], config_id=setup['joint']['id'],
                                                   generation=1, d=0, status='HEALTHY', reasons=[]))
        state.put('pile', 'current', dict(id=setup['pile_id'], F=0, initial_z=setup.get('z', 0)))


def normalize(command, raw):
    fields(raw, 'scenario_id request_id expected_version minute fact_id '+COMMANDS[command])
    result = dict(raw)
    for key, value in raw.items():
        if key in ('minute', 'from_minute', 'sample_minute'):
            result[key] = minute(value)
        elif key in ('generation', 'F', 'expected_version'):
            result[key] = number(value, integer=True)
        elif key in ('B', 'W', 'Er', 'Eset', 'Ptest', 's'):
            result[key] = number(value)
            if key == 'Eset' and result[key] == 0:
                raise Invalid('ENERGY_NOT_POSITIVE')
        elif key == 'inspection':
            fields(value, 'id source_id passed generation new_id')
            if type(value['passed']) is not bool:
                raise Invalid('INVALID_INSPECTION')
            result[key] = dict(id=identifier(value['id']), source_id=identifier(value['source_id']),
                               passed=value['passed'], generation=number(value['generation'], integer=True),
                               new_id=identifier(value['new_id']))
        elif key != 'previous_id' or value is not None:
            result[key] = identifier(value)
    return result


def execute(state, command, event):
    group, action = command.split('.')
    mode = state.mode
    if group != mode and not (mode == 'drive' and command in (
            'hammer.replace', 'soil.wait', 'joint.replace', 'joint.sample')):
        raise Invalid('MODE_MISMATCH')
    if group == 'drive':
        trial = action == 'retry'
        entry = hammer.budget(state, Fraction(event['Eset']))
        soil.ready(state, event, trial)
        joint.ready(state)
        penetration = soil.plan(state, entry['B'])
        energy = hammer.finish(state, event, entry, penetration['W'])
        soil.finish(state, event, penetration, trial)
        impact = joint.impact(state, event, entry['B'], energy['Er'])
        return dict(energy=energy, penetration=penetration, impact=impact)
    if command == 'hammer.hit':
        return hammer.finish(state, event, hammer.budget(state, Fraction(event['Eset'])), Fraction(event['W']))
    if command in ('soil.advance', 'soil.retry'):
        trial = action == 'retry'
        soil.ready(state, event, trial)
        return soil.finish(state, event, soil.plan(state, Fraction(event['B'])), trial)
    if command == 'joint.impact':
        return joint.impact(state, event, Fraction(event['B']), Fraction(event['Er']))
    handler = {'hammer.replace': hammer.replace, 'soil.wait': soil.wait,
               'joint.replace': joint.replace, 'joint.sample': joint.sample}[command]
    return handler(state, event)
