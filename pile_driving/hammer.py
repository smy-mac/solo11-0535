from fractions import Fraction
from .model import config, require


def configuration(raw):
    return config(raw, 'eta rho K0 k', 'xmax L', 'eta K0 xmax L', 'eta rho')


def ready(state):
    pad = state.active('pads')
    require(pad['status'] == 'READY', 'PAD_SPENT')
    return pad


def budget(state, energy, pad=None):
    if pad is None:
        pad = ready(state)
    require(pad['status'] == 'READY', 'PAD_SPENT')
    cfg = state.get('hammer_config', 'config')
    stiffness = Fraction(cfg['K0']) + pad['w'] * Fraction(cfg['k'])
    incoming = Fraction(cfg['eta']) * energy
    compression = min(cfg['xmax'], incoming // stiffness)
    loss = stiffness * compression
    return dict(config_id=cfg['id'], pad_id=pad['id'], generation=pad['generation'],
                w_before=pad['w'], K=stiffness, Eset=energy, Ein=incoming,
                efficiency_loss=energy-incoming, x=compression, P=loss, B=incoming-loss)


def finish(state, event, entry, work, pad=None):
    require(0 <= work <= entry['B'], 'WORK_EXCEEDS_BUDGET')
    cfg = state.get('hammer_config', 'config')
    remaining = entry['B'] - work
    rebound = Fraction(cfg['rho']) * remaining
    entry.update(W=work, U=remaining, Er=rebound, unused=remaining-rebound)
    entry['balanced'] = entry['Eset'] == sum(entry[k] for k in ('efficiency_loss', 'P', 'W', 'Er', 'unused'))
    state.put('energy', event['fact_id'], dict(entry, minute=event['minute'], source_id=event.get('source_id')))
    if pad is None:
        pad = state.active('pads')
    pad['w'] += 1
    if pad['w'] == cfg['L']:
        pad['status'] = 'SPENT'
    state.put('pads', pad['id'], pad)
    return entry


def replace(state, event):
    pad = state.active('pads')
    require(pad['generation'] == event['generation'], 'PAD_GENERATION')
    require(pad['status'] == 'SPENT', 'PAD_NOT_SPENT')
    new_id = event['new_id']
    require(state.get('pads', new_id) is None, 'PAD_ID_USED')
    pad['status'] = 'RETIRED'
    state.put('pads', pad['id'], pad)
    new = dict(id=new_id, generation=pad['generation']+1, w=0, status='READY',
               config_id=pad['config_id'], replacement_fact=event['fact_id'], predecessor=pad['id'])
    state.put('pads', new_id, new)
    return new
