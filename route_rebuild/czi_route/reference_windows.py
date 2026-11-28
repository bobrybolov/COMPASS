"""Check current Z support without opening images or annotation arrays."""
from .core import RouteError
from .prepared import ordered_z


def current_core(scene, window):
    sid = scene['id']
    if not window or window.get('stale') or scene.get('stale'):
        raise RouteError('WINDOW_REQUIRED', 'Нужно актуальное окно Z сцены '+sid+'.', scene=sid)
    sha = scene.get('source_sha256')
    if window.get('scene_key', sid) != sid or window.get('source_sha256', sha) != sha:
        raise RouteError('WINDOW_SOURCE_MISMATCH', 'Окно Z относится к другому исходнику сцены '+sid+'.', scene=sid)
    acquired = ordered_z(scene.get('source_z'))
    core = ordered_z(window.get('source_z'), 'WINDOW_Z_ORDER')
    if not set(core) <= set(acquired):
        raise RouteError('WINDOW_Z_SUPPORT', 'Окно выходит за приобретённые Z сцены '+sid+'.', scene=sid)
    return core


def require_reference_core(scene, window, reference_z):
    core = current_core(scene, window)
    covered = ordered_z(reference_z, 'REFERENCE_Z_ORDER')
    if core == covered:
        return core
    missing = sorted(set(core) - set(covered))
    extra = sorted(set(covered) - set(core))
    label = scene.get('name') or scene['id']
    message = f'{label} · окно Z {core[0]}–{core[-1]}, разметка Z {covered[0]}–{covered[-1]}.'
    if missing:
        message += ' Нужна проверенная разметка на исходных Z: '+', '.join(map(str, missing))+'.'
    else:
        message += ' Нужна редакция разметки, закреплённая на текущем окне.'
    raise RouteError('REFERENCE_Z_WINDOW_CHANGED', message, scene=scene['id'], expected_source_z=core,
                     reference_source_z=covered, missing_source_z=missing, outside_window_source_z=extra)
