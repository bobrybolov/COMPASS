"""P08 balanced exposure and paired TRAIN-only selection; no model/image IO."""
from __future__ import annotations

import copy
import math
import numpy as np

from .core import RouteError, identity, read_specification
from .sections import ORIENTATIONS


def protocol():
    return read_specification('08_Finetuning_adapter_v0.3/adapter_protocol_v0_3.json')


def parameters():
    return copy.deepcopy(protocol()['controller']['parameters'])


def d4(image, labels, support, flow, code):
    """Rotate CCW, then optionally reflect columns; vectors use row/column basis."""
    if type(code) is not int or not 0 <= code < 8:
        raise RouteError('D4_CODE', 'Нужен один из восьми поворотов/отражений D4.')
    k, flip = code % 4, code >= 4
    if (image.ndim != 3 or image.shape[0] != 3 or labels.ndim != 2
            or image.shape[1:] != labels.shape or support.shape != labels.shape
            or flow.shape != (2, *labels.shape)):
        raise RouteError('TRAIN_TILE_GRID', 'Изображение, метки, support и потоки должны иметь одну сетку.')
    a, b, s, f = [np.rot90(x, k, axes=(-2, -1)).copy() for x in (image, labels, support, flow)]
    dy, dx = f[0].copy(), f[1].copy()
    f[0], f[1] = ((dy, dx), (-dx, dy), (-dy, -dx), (dx, -dy))[k]
    if flip:
        a, b, s, f = [np.flip(x, axis=-1).copy() for x in (a, b, s, f)]
        f[1] *= -1
    return tuple(np.ascontiguousarray(x) for x in (a, b, s, f))


class BalancedSampler:
    """One tile per source/orientation, global M retained in each inner fold."""
    def __init__(self, pools, seed, training_sources=None, update=0, M=None):
        self.pools = copy.deepcopy(pools)
        if not pools or any(p.get('role') not in ('TRAIN', 'TRAIN_DEVELOPMENT', 'DEMO_TRAIN') for p in pools):
            raise RouteError('CHECK_TRAINING_FORBIDDEN', 'Sampler принимает только TRAIN-страты.')
        keys = [(p['source'], p['orientation']) for p in pools]
        sources = sorted({p['source'] for p in pools})
        if (len(sources) != 2 or len(set(keys)) != len(keys)
                or set(keys) != {(s, o) for s in sources for o in ORIENTATIONS}
                or any(not p['tiles'] or len(set(p['tiles'])) != len(p['tiles']) for p in pools)):
            raise RouteError('TRAIN_STRATA_INCOMPLETE', 'Нужны два источника и три непустые ориентации каждого.')
        if any(p['orientation'] not in ORIENTATIONS for p in pools):
            raise RouteError('TRAIN_STRATA_INCOMPLETE', 'Неизвестная ориентация.')
        self.seed = int(seed)
        self.sources = sorted(training_sources or sources)
        if not self.sources or not set(self.sources) <= set(sources):
            raise RouteError('FOLD_SOURCE', 'Источник fold отсутствует в frozen TRAIN.')
        self.M = max(len(p['tiles']) for p in pools)
        if M is not None and M != self.M:
            raise RouteError('TRAIN_EXPOSURE_CHANGED', 'M должен быть общим максимумом всех шести страт.')
        if type(update) is not int or update < 0:
            raise RouteError('TRAIN_SAMPLER_STATE', 'Неверный счётчик optimizer updates.')
        self.update = update
        self.manifest_hash = identity(pools)

    def batch(self):
        rows = []
        for p in sorted(self.pools, key=lambda p: (p['source'], ORIENTATIONS.index(p['orientation']))):
            if p['source'] not in self.sources:
                continue
            n = len(p['tiles']); loop, position = divmod(self.update, n)
            digest = identity({'seed': self.seed, 'stratum': [p['source'], p['orientation']], 'loop': loop})
            rng = np.random.default_rng(int(digest[:16], 16))
            index = int(rng.permutation(n)[position])
            code = int(identity({'seed': self.seed, 'update': self.update, 'stratum': [p['source'], p['orientation']]})[:8], 16) % 8
            rows.append({'source': p['source'], 'orientation': p['orientation'], 'tile': p['tiles'][index],
                         'augmentation': code, 'weight': 1 / (3 * len(self.sources))})
        return rows

    def advance(self):
        self.update += 1

    def state(self):
        return {'seed': self.seed, 'training_sources': self.sources, 'update': self.update,
                'M': self.M, 'pool_sha256': self.manifest_hash}

    @classmethod
    def restore(cls, pools, state):
        if identity(pools) != state['pool_sha256']:
            raise RouteError('TRAIN_SAMPLER_CHANGED', 'Изменился состав плиток.')
        return cls(pools, state['seed'], state['training_sources'], state['update'], state['M'])


def validation_cadence(Tv, Tc):
    if not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in [Tv, Tc]):
        raise RouteError('VALIDATION_COST_NOT_MEASURED', 'Нужны измеренные времена обеих полных 3D-проверок и сбалансированного цикла.')
    K = min(4, max(1, math.ceil(3 * Tv / Tc)))
    return {'K': K, 'validation_overhead': Tv / (Tv + K * Tc), 'Tv_seconds': Tv, 'Tc_seconds': Tc,
            'overhead_target_met': Tv / (Tv + K * Tc) <= .25}


class PairedController:
    """Exactly-once paired acquired-3D events. No predictions/2D proxies here."""
    def __init__(self, sources, baseline, M, K=1, profile_hash='SYNTHETIC_COMPONENT_TEST'):
        if len(sources) != 2 or len(set(sources)) != 2 or type(M) is not int or M < 1 or K not in range(1, 5):
            raise RouteError('TRAIN_CONTROLLER_PLAN', 'Нужны два TRAIN, M и измеренный K от 1 до 4.')
        self.sources = list(sources); self.M = M; self.K = K; self.profile_hash = profile_hash
        self.config = parameters()
        self.baseline = copy.deepcopy(baseline)
        for s in sources:
            self._metric(baseline[s])
        self.S0 = sum(baseline[s]['AP50'] for s in sources) / 2
        self.anchor = self.best_raw = self.S0
        self.bad = self.reductions = self.bad_deterioration = 0
        self.last_updates = 0; self.events = []; self.state_name = 'RUNNING'; self.lr_changes = []

    @staticmethod
    def _metric(row):
        for k in ['AP50', 'AP75']:
            x = row.get(k)
            if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or not 0 <= x <= 1:
                raise RouteError('TRAIN_VALIDATION_INCOMPLETE', 'Отсутствующая полная 3D-метрика не является plateau.')
        if type(row.get('positive_instances')) is not int or row['positive_instances'] < 1:
            raise RouteError('INSUFFICIENT_INNER_VALIDATION_SUPPORT', 'Оба TRAIN должны иметь положительный целевой reference.')

    def observe(self, event):
        if set(event)&{'score','admissible','action','anchor','raw_best','reductions'}:
            raise RouteError('TRAIN_METRIC_EVENT_CHANGED', 'Производные поля события вычисляет только контроллер.')
        payload = {k: v for k, v in event.items() if k != 'id'}
        if event.get('id') != identity(payload):
            raise RouteError('TRAIN_METRIC_EVENT_CHANGED', 'Не совпадает идентичность события 3D-валидации.')
        if any(x['id'] == event['id'] for x in self.events):
            return {'action': 'DUPLICATE_IGNORED', 'event_id': event['id']}
        if self.state_name != 'RUNNING':
            raise RouteError('TRAIN_CONTROLLER_TERMINAL', 'Контроллер уже остановлен.')
        updates = event.get('updates')
        if (type(updates) is not int or updates != self.last_updates + self.K * self.M
                or event.get('cycle') != updates // self.M or updates // self.M > 100):
            raise RouteError('TRAIN_VALIDATION_EXPOSURE', 'Нужна следующая полная пара при одной frozen дозе.')
        if event.get('profile_hash') != self.profile_hash or event.get('space') != 'ACQUIRED_CORE_3D':
            raise RouteError('TRAIN_VALIDATION_PROFILE', 'Нельзя заменять acquired-3D оценку другим профилем/2D proxy.')
        folds = event.get('folds', {})
        if set(folds) != {'A_to_B', 'B_to_A'}:
            raise RouteError('TRAIN_VALIDATION_INCOMPLETE', 'Нужны обе завершённые взаимные проверки.')
        rows = []
        for name, gradient, heldout in [('A_to_B', *self.sources), ('B_to_A', *reversed(self.sources))]:
            row = folds[name]
            if (row.get('gradient_source') != gradient or row.get('validation_source') != heldout
                    or row.get('role') not in ('TRAIN', 'TRAIN_DEVELOPMENT', 'DEMO_TRAIN') or not row.get('checkpoint')):
                raise RouteError('CHECK_TRAINING_FORBIDDEN', 'Нарушена изоляция gradient/held-out TRAIN источников.')
            self._metric(row); rows.append((heldout, row))
        score = sum(row['AP50'] for _, row in rows) / 2
        admissible = all(row[k] >= self.baseline[s][k] - self.config['max_fold_'+k+'_regression_vs_base'] - 1e-12
                         for s, row in rows for k in ['AP50', 'AP75'])
        if admissible:
            self.best_raw = max(self.best_raw, score)
        if admissible and score >= self.anchor + .005 - 1e-12:
            self.anchor = score; self.bad = 0
        else:
            self.bad += 1
        self.bad_deterioration = self.bad_deterioration + 1 if score <= self.best_raw - .03 + 1e-12 else 0
        action = 'CONTINUE'; cycle = event['cycle']
        if cycle >= 2 and self.bad_deterioration >= 2:
            self.state_name = action = 'VALIDATION_DETERIORATION'
        elif cycle >= 2 and self.bad >= 3:
            if self.reductions < 2:
                self.reductions += 1; self.bad = 0; action = 'REDUCE_LR'
                self.lr_changes.append({'after_update': updates, 'peak_lr': max(2.5e-6, 1e-5 * .5**self.reductions)})
            else:
                self.state_name = action = 'PLATEAU'
        if cycle >= 100 and self.state_name == 'RUNNING':
            self.state_name = action = 'LIMIT_REACHED'
        self.last_updates = updates
        row = dict(copy.deepcopy(event), score=score, admissible=admissible, action=action,
                   anchor=self.anchor, raw_best=self.best_raw, reductions=self.reductions)
        self.events.append(row)
        return row

    def learning_rate(self, update):
        if update < self.M:
            return 1e-6 + (1e-5 - 1e-6) * update / max(1, self.M - 1)
        peak = 1e-5
        for change in self.lr_changes:
            if update >= change['after_update']:
                peak = change['peak_lr']
        return peak

    def selected_policy(self):
        if self.state_name not in ('PLATEAU', 'VALIDATION_DETERIORATION', 'LIMIT_REACHED'):
            raise RouteError('TRAIN_SELECTION_NOT_TERMINAL', 'Отсутствует допустимая завершённая внутренняя траектория.')
        rows = [e for e in self.events if e['admissible']]
        best = max([self.S0] + [e['score'] for e in rows])
        candidates = [e for e in rows if e['score'] >= best - .005 - 1e-12 and e['score'] >= self.S0 + .005 - 1e-12]
        chosen = min(candidates, key=lambda e: e['updates']) if candidates else None
        return {'state': 'SELECTED_TRAINING_POLICY' if chosen else 'NO_INNER_GAIN',
                'stop_reason': self.state_name, 'selection_scope': 'LIMITED_SELECTION_NOT_CONVERGENCE' if self.state_name == 'LIMIT_REACHED' else 'BEST_OBSERVED_TRAIN_ONLY',
                'updates_per_fold': chosen['updates'] if chosen else None,
                'cycles': chosen['cycle'] if chosen else None, 'event_id': chosen['id'] if chosen else None,
                'baseline_score': self.S0, 'best_admissible_score': best,
                'lr_prefix': [self.learning_rate(u) for u in range(chosen['updates'])] if chosen else [],
                'profile_hash': self.profile_hash, 'biological_independence': False}

    def state(self):
        return copy.deepcopy(self.__dict__)

    @classmethod
    def restore(cls, state):
        obj = cls(state['sources'], state['baseline'], state['M'], state['K'], state['profile_hash'])
        for row in state['events']:
            obj.observe({k: v for k, v in row.items() if k not in ['score', 'admissible', 'action', 'anchor', 'raw_best', 'reductions']})
        if obj.state() != state:
            raise RouteError('TRAIN_CONTROLLER_CHANGED', 'Не воспроизводится сохранённое состояние контроллера.')
        return obj
