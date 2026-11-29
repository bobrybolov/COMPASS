"""Journal-width plates for the two main comparisons, using verified source tables."""
from study_inputs import study_value
from statistics import median

from figure_style_a import GUIDE, INK, LABEL, PROFILE_SYMBOLS, Plate
from plot_group_cells import measurements
from plot_group_profiles import read_xy_sections, verified_profiles
from style_a_profile_distances import add_distances

WEEKS = (1, 4, 6, 8)
MARKERS = ("TH", "NeuN", "DAPI")
CHANNEL_SYMBOLS = (("o", "white", INK), ("o", INK, INK), ("^", "white", INK))


def dec(v, n=1):
    return f"{v:,.{n}f}".replace(",", " ").replace(".", ",")


def page(height):
    p = Plate()
    p.fig.set_size_inches(180 / 25.4, height / 25.4)
    p.ax.set_ylim(height, 0)
    return p


def group_profiles():
    rows, xy = verified_profiles(), read_xy_sections()
    p = page(210)
    p.panel(3, 4, "a", study_value('current.style_a_manuscript_core.l28c23'))
    p.text(3, 11, study_value('current.style_a_manuscript_core.l29c18'))
    p.text(22, 11, study_value('current.style_a_manuscript_core.l30c19'))
    for x, label in zip((86, 103, 120, 142), ("C0, %", "C1, %", "C2, %", study_value('current.style_a_manuscript_core.l31c73'))):
        p.text(x, 11, label, align="right")
    p.text(177, 11, study_value('current.style_a_manuscript_core.l33c20'), align="right")
    p.line(3, 14, 177, 14, color=GUIDE)
    shares = []
    for i, week in enumerate(WEEKS):
        y = 17.5 + i * 5.0
        values = [int(rows["NeuN", week, comp]["N"]) for comp in range(3)]
        n = int(rows["NeuN", week, 0]["eligible"])
        assigned = sum(values)
        assert assigned == int(rows["NeuN", week, 0]["assigned"])
        ratios = [100 * v / n for v in [*values, n - assigned]]
        shares.append(ratios)
        p.text(3, y, (f'{week}' + study_value('current.style_a_manuscript_core.l44c21part1')))
        for k, (shape, face, edge) in enumerate(PROFILE_SYMBOLS):
            p.mark(23 + ratios[k], y + (-1.5, -.5, .5, 1.5)[k], shape, face, size=3.6, edge=edge)
        for x, v in zip((86, 103, 120, 142), ratios):
            p.text(x, y, dec(v), align="right")
        p.text(177, y, f"{assigned}/{n} · {dec(100 * assigned / n)}%", align="right")
    p.scale(23, 63, 35.9, (0, 10, 20, 30, 40))
    medians = " / ".join(dec(median(col)) for col in zip(*shares))  # all eligible somata
    p.text(3, 43.2, (study_value('current.style_a_manuscript_core.l52c20part0') + f'{medians}' + study_value('current.style_a_manuscript_core.l52c20part2')), color=LABEL)
    assigned_rates = [100-r[3] for r in shares]
    p.text(3, 47.2, (study_value('current.style_a_manuscript_core.l54c20part0') + f'{dec(median(assigned_rates))}' + '%  (' + f'{dec(min(assigned_rates))}' + '–' + f'{dec(max(assigned_rates))}' + '%).'), color=LABEL)
    p.line(3, 50, 177, 50, color=GUIDE)
    add_distances(p, WEEKS, shares)
    p.panel(3, 107, "c", study_value('current.style_a_manuscript_core.l57c25'))
    p.panel(88, 107, "d", study_value('current.style_a_manuscript_core.l58c26'))
    p.text(3, 113, study_value('current.style_a_manuscript_core.l59c19'))
    p.text(25, 113, study_value('current.style_a_manuscript_core.l60c20'))
    p.text(80, 113, study_value('current.style_a_manuscript_core.l61c20'), align="right")
    p.text(91, 113, study_value('current.style_a_manuscript_core.l62c20'))
    p.text(175.8, 113, study_value('current.style_a_manuscript_core.l63c23'), align="right")
    dapi_values = []
    for i, week in enumerate(WEEKS):
        row = rows["DAPI", week, 2]
        n, total = int(row["N"]), int(row["eligible"])
        proportion = 100 * n / total
        dapi_values.append(proportion)
        y = 119.2 + i * 6.7
        p.text(3, y, (f'{week}' + study_value('current.style_a_manuscript_core.l71c21part1')))
        p.mark(24 + proportion * .30, y, "s", "white", edge=INK)
        p.text(80, y, f"{n} / {total}" + (" *" if int(row["n_rank1_ties"])>1 else ""), align="right")
        counts = []
        for k, (shape, face, edge) in enumerate(PROFILE_SYMBOLS[:3]):
            v, count, _ = xy[week,k]
            assert 0 < v < study_value('current.style_a_manuscript_core.l77c27')
            p.mark(91 + 47*v/220, y + (-1.2,0,1.2)[k], shape, face, edge=edge)
            counts.append(str(count))
        p.text(175, y, " / ".join(counts), align="right")
    p.scale(24, 54, 144, (0, 50, 100))
    p.scale(91, 138, 144, (0, 55, 110, 165, 220))
    # The exact areas and counts remain visible even when two points are close in print.
    p.text(3, 153, (study_value('current.style_a_manuscript_core.l84c19part0') + f'{dec(median(dapi_values))}' + '%.'), color=LABEL)
    p.text(3, 158, study_value('current.style_a_manuscript_core.l85c19'), color=LABEL)
    p.text(89, 153, study_value('current.style_a_manuscript_core.l86c20'), color=LABEL)
    for x, label in zip((115, 138, 159), ("C0", "C1", "C2")):
        p.text(x, 153, label, align="right", color=LABEL)
    for i, week in enumerate(WEEKS):
        y = 158 + i * 5
        p.text(89, y, (f'{week}' + study_value('current.style_a_manuscript_core.l91c22part1')))
        for k, x in enumerate((115, 138, 159)):
            p.text(x, y, dec(xy[week,k][0]), align="right")
    p.text(3, 165, study_value('current.style_a_manuscript_core.l94c19'), color=LABEL)
    p.text(3, 171, study_value('current.style_a_manuscript_core.l95c19'), color=LABEL)
    p.line(3, 178, 177, 178, color=GUIDE)
    p.text(3, 183, study_value('current.style_a_manuscript_core.l97c19'), bold=True)
    for x, (shape, face, edge), label in zip((4, 45, 89, 126), PROFILE_SYMBOLS,
                                            (study_value('current.style_a_manuscript_core.l99c45'), study_value('current.style_a_manuscript_core.l99c76'), study_value('current.style_a_manuscript_core.l99c107'), study_value('current.style_a_manuscript_core.l99c131'))):
        p.mark(x,189,shape,face,edge=edge)
        p.text(x+3,189,label)
    p.text(3, 196, study_value('current.style_a_manuscript_core.l102c19'), color=LABEL)
    p.text(3, 202, study_value('current.style_a_manuscript_core.l103c19'), color=LABEL)
    return p.fig


def group_cells():
    survey, data = measurements()
    p = page(131)
    panels = (("a", study_value('current.style_a_manuscript_core.l110c20'), study_value('current.style_a_manuscript_core.l110c42'), "density", (0, 25, 50, 75, 100), 1000, 0),
              ("b", study_value('current.style_a_manuscript_core.l111c20'), study_value('current.style_a_manuscript_core.l111c49'), "volume_um3", (0, 300, 600, 900, study_value('current.style_a_manuscript_core.l111c110')), 1, 0),
              ("c", study_value('current.style_a_manuscript_core.l112c20'), study_value('current.style_a_manuscript_core.l112c46'), "sphericity", (.60, .65, .70, .75, .80), 1, 3))
    p.text(3, 4, study_value('current.style_a_manuscript_core.l113c17'), bold=True)
    for j, (key, name, unit, feat, ticks, factor, _) in enumerate(panels):
        x = 24 + 52 * j
        p.panel(x,4,key,name)
        p.text(x,10,unit,color=LABEL)
        if j == 0:
            p.text(3, 10, study_value('current.style_a_manuscript_core.l119c26'), color=LABEL)
        x0, x1 = x, x+44
        for k, week in enumerate(WEEKS):
            y = 21 + 9*k
            if j == 0:
                p.text(3,y,(f'{week}' + study_value('current.style_a_manuscript_core.l124c27part1')))
            for q,(species,(shape,face,edge)) in enumerate(zip(MARKERS,CHANNEL_SYMBOLS)):
                val = data[feat][species][k] / factor
                assert ticks[0] <= val <= ticks[-1], (feat, species, val)
                xp = x0 + (x1-x0)*(val-ticks[0])/(ticks[-1]-ticks[0])
                p.mark(xp,y+(-1.6,0,1.6)[q],shape,face,edge=edge)
        p.line(x0,55,x1,55)
        for tick in ticks:
            xp = x0 + (x1-x0)*(tick-ticks[0])/(ticks[-1]-ticks[0])
            p.line(xp,55,xp,56.3)
            p.text(xp,59,dec(tick,2 if feat=="sphericity" else 0),align="center",color=LABEL)
    for x, species, (shape, face, edge) in zip((24, 76, 128), (study_value('current.style_a_manuscript_core.l135c63'),study_value('current.style_a_manuscript_core.l135c77'),study_value('current.style_a_manuscript_core.l135c93')), CHANNEL_SYMBOLS):
        p.mark(x,66,shape,face,edge=edge)
        p.text(x+3,66,species)
    p.line(3,71,177,71,color=GUIDE)
    p.text(3,76,study_value('current.style_a_manuscript_core.l139c16'),bold=True)
    p.text(3,82,study_value('current.style_a_manuscript_core.l140c16'),color=LABEL)
    for x, label in zip((75,119,175), (study_value('current.style_a_manuscript_core.l141c39'),study_value('current.style_a_manuscript_core.l141c73'),study_value('current.style_a_manuscript_core.l141c96'))):
        p.text(x,82,label,align="right",color=LABEL)
    for k, species in enumerate(MARKERS):
        y=88+k*6
        p.text(3,y,species)
        for x, (_, _, _, feat, _, _, digits) in zip((75,119,175), panels):
            v = data[feat][species]
            p.text(x,y,f"{dec(median(v),digits)} ({dec(min(v),digits)}–{dec(max(v),digits)})",align="right")
    p.line(3,105,177,105,color=GUIDE)
    values = " / ".join(dec(survey[w][2],5) for w in WEEKS)
    p.text(3,111,(study_value('current.style_a_manuscript_core.l151c17part0') + f'{values}' + study_value('current.style_a_manuscript_core.l151c17part2')),color=LABEL)
    p.text(3,117,study_value('current.style_a_manuscript_core.l152c17'),color=LABEL)
    p.text(3,123,study_value('current.style_a_manuscript_core.l153c17'),color=LABEL)
    return p.fig
