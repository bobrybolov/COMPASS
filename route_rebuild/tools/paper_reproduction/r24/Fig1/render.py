"""Reproduce COMPASS manuscript figure 1 from the data in this directory."""
from pathlib import Path
import csv
import hashlib
import json
import math

import matplotlib as mpl
mpl.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
from matplotlib.ticker import FuncFormatter
import numpy as np
from PIL import Image


HERE = Path(__file__).resolve().parent
DATA = HERE / 'data'
WIDTH_MM = 160
INK = '#23282B'
SECONDARY = '#4E575C'
GRID = '#D6DADB'
MUTED = '#748087'
COLORS = {'TH': '#8B604C', 'NeuN': '#34636C', 'DAPI': '#6E6080'}
CHANNELS = {'TH': '488_soma', 'NeuN': '647_soma', 'DAPI': 'DAPI_nucleus'}
MICE = ('M1', 'M2', 'M3', 'M4')
POINTS = ('o', 's', '^', 'D')
SOURCE_SHA = {
    'S17C_fields.csv': '73b164cae56ab7dac1264889beac8fe790477b82dd13360cdba2116831ee5471',
    'S17D_density.csv': 'c64fb25e6b421b054af490ae171d4cc6b3ca93efa43b3da06691389496534668',
    'per_mouse_base_local.csv': '9dabc6adffb3a491f0b78cab0ade6379766f0fb8bf49db36ae5607a5637184ee',
    'per_mouse_fixed_local.csv': 'b6c57cef76ad434a2f52fdaf0594c8d30484535440f974316eb64ffd339fb14d',
}
mpl.rcParams.update({
    'font.family': 'DejaVu Sans', 'font.size': 8, 'pdf.fonttype': 42,
    'svg.fonttype': 'none', 'svg.hashsalt': 'compass-revision-20-figure-1',
    'axes.spines.right': False, 'axes.spines.top': False,
    'axes.edgecolor': SECONDARY, 'axes.linewidth': 0.6,
    'text.color': INK, 'axes.labelcolor': INK, 'xtick.color': SECONDARY,
    'ytick.color': SECONDARY, 'xtick.major.size': 2.4, 'ytick.major.size': 2.4,
    'xtick.labelsize': 7.5, 'ytick.labelsize': 7.5, 'savefig.facecolor': 'white',
})
LOCALE = FuncFormatter(lambda value, _: f'{value:g}'.replace('-', '−').replace('.', ','))


def read_csv(name):
    with (DATA / name).open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def require_hash(name, sha):
    if hashlib.sha256((DATA / name).read_bytes()).hexdigest() != sha:
        raise ValueError(f'Input checksum mismatch: {name}')


def read_checked_data():
    passport = json.loads((DATA / 'passport.json').read_text())
    require_hash('title.png', passport['title_sha256'])
    require_hash('V_RGB.npy', passport['V_RGB_numpy_sha256'])
    for name, digest in SOURCE_SHA.items():
        require_hash(name, digest)
    assert passport['selected_1based_inclusive'] == [3, 11]
    assert passport['cover_1based'] == 5 and passport['scene_name'] == 'P32'
    historical = {(r['target'], r['week'], r['variant']): r
                  for r in read_csv('per_mouse_base_local.csv')}
    fixed = {(r['marker'], r['week']): r for r in read_csv('per_mouse_fixed_local.csv')}
    rows = read_csv('panel_data.csv')
    assert len(rows) == len({(r['marker'], r['mouse']) for r in rows}) == 12
    for row in rows:
        marker, week = row['marker'], row['week']
        base = historical[CHANNELS[marker], week, 'BASE_Z8']
        local = historical[CHANNELS[marker], week, 'LOCAL_Z8']
        common = fixed[marker, week]
        assert int(row['CHECK_fields']) == int(base['scored_fields']) == int(common['fields']) == 4
        assert int(row['N_GT_FULL_9Z']) == int(base['N_GT']) == int(common['local_N_GT']) == int(common['fixed_N_GT'])
        assert float(row['BASE_Z8_AP50']) == float(base['AP50_micro'])
        assert float(row['LOCAL_Z8_AP50']) == float(local['AP50_micro']) == float(common['local_AP50'])
        assert float(row['FIXED100_Z8_AP50']) == float(common['fixed_AP50'])
        assert float(row['LOCAL_Z8_MAE']) == float(local['field_MAE']) == float(common['local_field_MAE'])
        assert float(row['FIXED100_Z8_MAE']) == float(common['fixed_field_MAE'])
        assert float(row['delta_MAE_fixed_minus_local']) == float(row['FIXED100_Z8_MAE']) - float(row['LOCAL_Z8_MAE'])
    assert [(r['mouse'], r['marker']) for r in rows if 'FIXED' in r['local_mode']] == [('M2', 'NeuN')]
    # Validate the sum of predictions over the same four fields in both arms
    # against the supplementary tables. This is a relative difference of
    # sums, distinct from the difference of field-wise MAEs in panel d.
    by_field = read_csv('S17C_fields.csv')
    full = [r for r in read_csv('S17D_density.csv') if r['domain']=='FULL_9Z']
    totals = {(r['marker'],r['week']):r for r in full}
    assert len(full)==len(totals)==12 and len(by_field)==144
    matrix = []
    for row in rows:
        marker, week = row['marker'], row['week']
        summary = totals[marker,week]
        gt = int(row['N_GT_FULL_9Z'])
        assert gt==int(summary['N_GT'])>0
        assert int(summary['fields'])==4
        seen = {}
        output = dict(marker=marker, mouse=row['mouse'], week=week, domain='FULL_9Z', fields=4, N_GT=gt)
        for variant, prefix in [('LOCAL','local'), ('FIXED100','fixed')]:
            series = [r for r in by_field if (r['marker'],r['week'],r['variant'])==(marker,week,variant)]
            current = {r['field']:int(r['N_GT']) for r in series}
            assert len(series)==len(current)==4 and sum(current.values())==gt
            assert not seen or seen==current
            seen = current
            for f in series:
                assert int(f['N_pred'])-int(f['N_GT']) == int(f['count_error_FULL_9Z'])
            count = sum(int(r['N_pred']) for r in series)
            assert count==int(summary[prefix+'_N'])
            assert count-gt==int(summary[prefix+'_signed_count_error'])
            mae = sum(abs(int(r['count_error_FULL_9Z'])) for r in series)/4
            assert mae==float(row[variant+'_Z8_MAE'])==float(summary[prefix+'_field_count_MAE'])
            signed = 100*(count-gt)/gt
            assert math.isclose(signed,float(summary[prefix+'_relative_error_percent']),abs_tol=1e-10)
            row[variant+'_signed_pct']=signed
            output[variant+'_N']=count
            output[variant+'_signed_pct']=signed
        matrix.append(output)
    with (DATA/'panel_e.csv').open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=matrix[0].keys(),lineterminator='\n')
        writer.writeheader()
        writer.writerows(matrix)
    return passport, rows


class Plate:
    """Panel positions and sizes are given in millimetres from the upper left."""
    def __init__(self):
        self.fig = plt.figure(figsize=(WIDTH_MM / 25.4, WIDTH_MM / 25.4), facecolor='white')

    def axis(self, x, y, w, h):
        return self.fig.add_axes([x / WIDTH_MM, 1 - (y + h) / WIDTH_MM, w / WIDTH_MM, h / WIDTH_MM])

    def text(self, x, y, label, size=8, **kwargs):
        return self.fig.text(x / WIDTH_MM, 1 - y / WIDTH_MM, label,
                             fontsize=size, va='center', **kwargs)

    def title(self, x, y, letter, title):
        self.text(x, y, letter, size=10.4, weight='bold')
        self.text(x + 5.2, y, title, size=9.35, weight='bold')

    def line(self, x1, y1, x2, y2, color=GRID, width=0.65, style='-'):
        self.fig.add_artist(Line2D([x1 / WIDTH_MM, x2 / WIDTH_MM],
                                   [1 - y1 / WIDTH_MM, 1 - y2 / WIDTH_MM],
                                   transform=self.fig.transFigure, color=color,
                                   linewidth=width, linestyle=style, solid_capstyle='butt'))

    def marker(self, x, y, mark, size=4.2, edge=MUTED, face='white'):
        self.fig.add_artist(Line2D([x / WIDTH_MM], [1-y / WIDTH_MM],
                                   transform=self.fig.transFigure, linestyle='none',
                                   marker=mark, ms=size, markeredgecolor=edge,
                                   markerfacecolor=face, markeredgewidth=0.9))

    def image(self, x, y, w, h, array):
        ax = self.axis(x, y, w, h)
        ax.imshow(array, interpolation='nearest', aspect='auto', cmap='gray', vmin=0, vmax=255)
        ax.axis('off')


def microscopy(p, passport):
    p.title(1, 3.2, 'a', 'Оптическое окно · M4, P32')
    rgb = np.load(DATA / 'V_RGB.npy')
    cover = np.asarray(Image.open(DATA / 'title.png').convert('RGB'))
    assert rgb.shape == (18, 512, 512, 3) and cover.shape == (1024, 1024, 3)
    x, y, width = 5, 8.5, 44
    ycut = 221
    p.image(x, y, width, width, cover)
    line_y = y + (ycut + .5) / rgb.shape[1] * width
    for px, shape in ((3.5, '>'), (50.5, '<')):
        p.marker(px, line_y, shape, size=3.6, edge=INK, face=INK)
    for i, (name, color) in enumerate((('NeuN', '#A33734'), ('TH', '#007247'), ('DAPI', '#395CAA'))):
        yy = y + i * 15
        p.image(53, yy, 14, 14, rgb[passport['cover_1based'] - 1, :, :, i])
        p.text(68.7, yy + 7, name, size=7.6, weight='bold', color=color, rotation=90, ha='center')
    p.text(5, 55.2, 'XY · плоскость 5', size=7.6)
    p.text(68.7, 55.2, 'Шкала 20 мкм', size=7.6, ha='right')
    top = 58.2
    dz, _, dx = passport['spacing_view_zyx_um']
    # Preserve the physical aspect ratio of the XZ cross-section.
    displayed_slice_height = width * dz / (rgb.shape[2] * dx)
    p.image(x, top, width, 18 * displayed_slice_height,
            np.repeat(rgb[:, ycut, :, :], 24, axis=0))
    for z in (1, 11, 18):
        p.text(3.9, top + (z - .5) * displayed_slice_height, str(z), size=7.0, ha='right')
    # Boundaries between native planes 2/3 and 11/12.
    for boundary in (2, 11):
        yy = top + boundary * displayed_slice_height
        p.line(x, yy, x + width, yy, color='white', width=0.8, style=(0, (3, 2)))
        p.line(x + width + .25, yy, x + width + 2.1, yy, color='#8F671F', width=1.1)
    p.line(x + width + 2, top + 2 * displayed_slice_height,
           x + width + 2, top + 11 * displayed_slice_height, color='#8F671F', width=1.1)
    p.text(53, 62, 'XZ · окно', size=7.5, color=SECONDARY)
    p.text(53, 67, '3–11', size=9.1, weight='bold', color='#80591D')
    p.text(53, 72.5, 'из 18', size=7.5, color=SECONDARY)


def diagram(p):
    p.title(75, 3.2, 'b', 'Дообучение и проверка моделей')
    x = 76
    p.text(x, 10.1, '8 TRAIN', size=8.5, weight='bold')
    p.text(x + 15.8, 10.1, '2 стека на мышь и канал, 4 мыши', size=8.0)
    p.line(x, 14.0, 159.5, 14.0)
    for yy, name, text in (
        (19.1, 'LOCAL', 'Два стека одной мыши'),
        (28.8, 'FIXED100', 'Восемь стеков, 100 эпох'),
        (38.5, 'Подбор эпох', 'Восемь стеков четырёх мышей'),
    ):
        p.text(x, yy, name, size=8.0, weight='bold')
        p.text(x + 24.7, yy, text, size=8)
    for yy, text in ((23.4, '11 адаптивных моделей и 1 за 100 эпох'),
                     (33.1, '3 модели, по одной на канал'),
                     (42.8, 'Эпоха не выбрана ни для одного канала')):
        p.text(x + 24.7, yy, text, size=7.2, color=SECONDARY)
    p.line(x, 47.1, 159.5, 47.1)
    p.text(x, 52.3, '16 CHECK', size=8.5, weight='bold')
    p.text(x + 17.6, 52.3, '4 других стека каждой мыши', size=8.0)
    p.text(x, 57.1, 'Один вход W и общий для каждого канала профиль G0', size=7.35)
    p.line(x, 62.0, 159.5, 62.0)
    p.text(x, 67.0, 'Измерения в серии из 714 полей', size=8.15, weight='bold')
    p.text(x, 71.8, 'BASE — профили NeuN. LOCAL — пары, счёт и соседство.', size=7.3)
    p.text(x, 76.4, 'Флюоресценцию измеряли в масках на исходном стеке.', size=7.55)


def plots(p, rows):
    p.line(1, 80.4, 159.5, 80.4)
    p.title(1, 85.0, 'c', 'Совпадение масок с разметкой')
    for j, (mouse, marker) in enumerate(zip(MICE, POINTS)):
        x = 78.9 + 12.6 * j
        p.marker(x, 84.9, marker)
        p.text(x + 2.6, 85.0, mouse, size=7.6)
    p.line(131, 84.9, 136.5, 84.9, width=1.65, color=INK)
    p.text(138.1, 85.0, 'среднее', size=7.6)
    p.title(1, 122.2, 'd', 'Разность средних абс. ошибок')
    p.text(6.2, 127.0, 'FIXED100 − LOCAL, объектов на поле', size=7.65)
    for i, (channel, color) in enumerate(COLORS.items()):
        group = [r for r in rows if r['marker'] == channel]
        group.sort(key=lambda r: int(r['week']))
        assert [r['mouse'] for r in group] == list(MICE)
        left = 10.5 + 51.1 * i
        p.text(left + 18.4, 91.2, channel, size=8.4, weight='bold', color=color, ha='center')
        ax = p.axis(left, 94.2, 41, 18.6)
        ax.set_axisbelow(True)
        ax.grid(axis='y', color=GRID, linewidth=.55)
        keys = ('BASE_Z8_AP50','LOCAL_Z8_AP50','FIXED100_Z8_AP50')
        scores = np.array([[float(r[key]) for key in keys] for r in group])
        for series, shape in zip(scores, POINTS):
            ax.plot(range(3), series, color=MUTED, lw=.62, marker=shape, mec=MUTED,
                    mfc='white', mew=.85, ms=3.8, solid_capstyle='round')
        ax.plot(range(3), scores.mean(axis=0), color=color, lw=1.7, marker='_',
                markersize=6.5, markeredgewidth=1.4)
        if channel == 'NeuN':
            ax.annotate('*', (1, scores[1, 1]), xytext=(3, 0), textcoords='offset points',
                        fontsize=9, weight='bold', color=INK, va='bottom')
        ax.set(xlim=(-.28, 2.28), ylim=(0,.805), xticks=[0,1,2], yticks=[0,.4,.8],
               xticklabels=['BASE','LOCAL','FIXED100'])
        ax.yaxis.set_major_formatter(LOCALE)
        ax.tick_params(pad=1.9)
        if i == 0:
            ax.set_ylabel('3D AP50', fontsize=7.5, labelpad=0.8)
        else:
            ax.tick_params(axis='y', labelleft=False)
        center = 15.6 + 20.25*i
        p.text(center, 131.4, channel, size=7.7, weight='bold', color=color, ha='center')
        bx = p.axis(center-8.8, 133.65, 17.6, 18.5)
        bx.set_axisbelow(True)
        bx.grid(axis='x', color=GRID, lw=.55)
        bx.axvline(0, color=SECONDARY, lw=.75, ls=(0, (2.5, 2.0)))
        delta = np.array([float(r['delta_MAE_fixed_minus_local']) for r in group])
        for y, (value, marker) in enumerate(zip(delta, POINTS)):
            bx.plot([0, value], [y, y], color='#BCC5C8', lw=.8)
            bx.plot(value, y, marker, mfc='white', mec=MUTED, mew=.9, ms=3.8)
        bx.plot([0, delta.mean()], [4,4], color=color, lw=1.7)
        bx.plot(delta.mean(), 4, '|', color=color, ms=5.1, mew=1.4)
        bx.set(xlim=(-5.1,5.1), ylim=(4.5,-.5), xticks=[-4,0,4],
               yticks=range(5), yticklabels=[*MICE,'Ср.'])
        bx.xaxis.set_major_formatter(LOCALE)
        bx.spines['left'].set_visible(False)
        bx.tick_params(axis='y', length=0, pad=2, labelleft=(i == 0))
        bx.tick_params(axis='x', pad=1.7)
    p.text(1, 158.1, '* NeuN у M2 · локальная модель за 100 эпох.', size=7.25, color=SECONDARY)


def signed_matrix(p, rows):
    p.line(68, 120.5, 68, 158.6)
    p.title(71, 122.2, 'e', 'Ошибка счёта со знаком, %')
    values = {(r['marker'], r['mouse']):r for r in rows}
    for j, mouse in enumerate(MICE):
        p.text(78.1, 135.5+3.7*j, mouse, size=7.5, ha='right', color=SECONDARY)
    for k, variant in enumerate(('LOCAL','FIXED100')):
        start = 79.4 + k*40.8
        cell_width = 13
        p.text(start+1.5*cell_width, 127.0, variant, size=7.65, ha='center', weight='bold')
        p.line(start, 129, start+cell_width*3, 129)
        for i, (channel, color) in enumerate(COLORS.items()):
            x = start+cell_width*(i+.5)
            p.text(x, 131.4, channel, size=7.7, ha='center', color=color, weight='bold')
            for j, mouse in enumerate(MICE):
                row = values[channel,mouse]
                value = row[variant+'_signed_pct']
                y = 135.5 + 3.7*j
                label = f'{value:+.1f}'.replace('-','−').replace('.',',')
                tint = '#B47348' if value>0 else '#408395'
                opacity = .035 + min(1.,abs(value)/35.)*.38
                p.fig.add_artist(Rectangle(((x-cell_width/2+.08)/WIDTH_MM, 1-(y+1.77)/WIDTH_MM),
                            (cell_width-.16)/WIDTH_MM, 3.54/WIDTH_MM,
                            facecolor=tint, alpha=opacity, edgecolor='none',
                            transform=p.fig.transFigure, zorder=1))
                p.text(x, y, label, size=8, ha='center')
    p.text(71, 152.8, 'Сравнение с разметкой по сумме четырёх полей.', size=7.45, color=SECONDARY)
    p.text(71, 157.4, '«+» — избыток обнаружений, «−» — дефицит.', size=7.45, color=SECONDARY)


def main():
    passport, table = read_checked_data()
    plate = Plate()
    microscopy(plate, passport)
    diagram(plate)
    plots(plate, table)
    signed_matrix(plate, table)
    plate.fig.canvas.draw()
    renderer = plate.fig.canvas.get_renderer()
    for label in plate.fig.texts:
        bounds = label.get_window_extent(renderer)
        frame = plate.fig.bbox
        if bounds.xmin < frame.xmin or bounds.ymin < frame.ymin or bounds.xmax > frame.xmax or bounds.ymax > frame.ymax:
            raise ValueError(f'Text outside figure: {label.get_text()}')
    for suffix in ('pdf','svg','png'):
        metadata = {'Creator':'COMPASS manuscript', 'CreationDate':None, 'ModDate':None} if suffix == 'pdf' else {'Date':None} if suffix == 'svg' else {}
        plate.fig.savefig(HERE / f'Fig1.{suffix}', dpi=600, metadata=metadata)
    plt.close(plate.fig)


if __name__ == '__main__':
    main()
