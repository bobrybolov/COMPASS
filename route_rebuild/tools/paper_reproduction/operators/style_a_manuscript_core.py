"""Journal-width plates for the two main comparisons, using verified source tables."""
from study_inputs import study_value
from statistics import median

from figure_style_a import GUIDE, INK, LABEL, PROFILE_SYMBOLS, Plate
from plot_group_cells import measurements
from plot_group_profiles import read_xy_sections, verified_profiles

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
    p = page(157)
    p.panel(3, 4, "a", study_value('style_a_manuscript_core.l27c23'))
    p.text(3, 11, study_value('style_a_manuscript_core.l28c18'))
    p.text(22, 11, study_value('style_a_manuscript_core.l29c19'))
    for x, label in zip((86, 103, 120, 142), ("C0, %", "C1, %", "C2, %", study_value('style_a_manuscript_core.l30c73'))):
        p.text(x, 11, label, align="right")
    p.text(177, 11, study_value('style_a_manuscript_core.l32c20'), align="right")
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
        p.text(3, y, (f'{week}' + study_value('style_a_manuscript_core.l43c21part1')))
        for k, (shape, face, edge) in enumerate(PROFILE_SYMBOLS):
            p.mark(23 + ratios[k], y + (-1.5, -.5, .5, 1.5)[k], shape, face, size=3.6, edge=edge)
        for x, v in zip((86, 103, 120, 142), ratios):
            p.text(x, y, dec(v), align="right")
        p.text(177, y, f"{assigned} / {n}", align="right")
    p.scale(23, 63, 35.9, (0, 10, 20, 30, 40))
    medians = " / ".join(dec(median(col)) for col in zip(*shares))  # all eligible somata
    p.text(3, 43.2, (study_value('style_a_manuscript_core.l51c20part0') + f'{medians}' + study_value('style_a_manuscript_core.l51c20part2')), color=LABEL)
    assigned_rates = [100-r[3] for r in shares]
    p.text(3, 47.2, (study_value('style_a_manuscript_core.l53c20part0') + f'{dec(median(assigned_rates))}' + '%  (' + f'{dec(min(assigned_rates))}' + '–' + f'{dec(max(assigned_rates))}' + '%).'), color=LABEL)
    p.line(3, 50, 177, 50, color=GUIDE)
    p.panel(3, 54, "b", study_value('style_a_manuscript_core.l55c24'))
    p.panel(88, 54, "c", study_value('style_a_manuscript_core.l56c25'))
    p.text(3, 60, study_value('style_a_manuscript_core.l57c18'))
    p.text(25, 60, study_value('style_a_manuscript_core.l58c19'))
    p.text(80, 60, study_value('style_a_manuscript_core.l59c19'), align="right")
    p.text(91, 60, study_value('style_a_manuscript_core.l60c19'))
    p.text(175.8, 60, study_value('style_a_manuscript_core.l61c22'), align="right")
    dapi_values = []
    for i, week in enumerate(WEEKS):
        row = rows["DAPI", week, 2]
        n, total = int(row["N"]), int(row["eligible"])
        proportion = 100 * n / total
        dapi_values.append(proportion)
        y = 66.2 + i * 6.7
        p.text(3, y, (f'{week}' + study_value('style_a_manuscript_core.l69c21part1')))
        p.mark(24 + proportion * .30, y, "s", "white", edge=INK)
        p.text(80, y, f"{n} / {total}" + (" *" if int(row["n_rank1_ties"])>1 else ""), align="right")
        counts = []
        for k, (shape, face, edge) in enumerate(PROFILE_SYMBOLS[:3]):
            v, count, _ = xy[week,k]
            assert 0 < v < study_value('style_a_manuscript_core.l75c27')
            p.mark(91 + 47*v/220, y + (-1.2,0,1.2)[k], shape, face, edge=edge)
            counts.append(str(count))
        p.text(175, y, " / ".join(counts), align="right")
    p.scale(24, 54, 91, (0, 50, 100))
    p.scale(91, 138, 91, (0, 55, 110, 165, 220))
    # The exact areas and counts remain visible even when two points are close in print.
    p.text(3, 100, (study_value('style_a_manuscript_core.l82c19part0') + f'{dec(median(dapi_values))}' + '%.'), color=LABEL)
    p.text(3, 105, study_value('style_a_manuscript_core.l83c19'), color=LABEL)
    p.text(89, 100, study_value('style_a_manuscript_core.l84c20'), color=LABEL)
    for x, label in zip((115, 138, 159), ("C0", "C1", "C2")):
        p.text(x, 100, label, align="right", color=LABEL)
    for i, week in enumerate(WEEKS):
        y = 105 + i * 5
        p.text(89, y, (f'{week}' + study_value('style_a_manuscript_core.l89c22part1')))
        for k, x in enumerate((115, 138, 159)):
            p.text(x, y, dec(xy[week,k][0]), align="right")
    p.text(3, 112, study_value('style_a_manuscript_core.l92c19'), color=LABEL)
    p.text(3, 118, study_value('style_a_manuscript_core.l93c19'), color=LABEL)
    p.line(3, 125, 177, 125, color=GUIDE)
    p.text(3, 130, study_value('style_a_manuscript_core.l95c19'), bold=True)
    for x, (shape, face, edge), label in zip((4, 45, 89, 126), PROFILE_SYMBOLS,
                                            (study_value('style_a_manuscript_core.l97c45'), study_value('style_a_manuscript_core.l97c76'), study_value('style_a_manuscript_core.l97c107'), study_value('style_a_manuscript_core.l97c131'))):
        p.mark(x,136,shape,face,edge=edge)
        p.text(x+3,136,label)
    p.text(3, 143, study_value('style_a_manuscript_core.l100c19'), color=LABEL)
    p.text(3, 149, study_value('style_a_manuscript_core.l101c19'), color=LABEL)
    return p.fig


def group_cells():
    survey, data = measurements()
    p = page(131)
    panels = (("a", study_value('style_a_manuscript_core.l108c20'), study_value('style_a_manuscript_core.l108c42'), "density", (0, 25, 50, 75, 100), 1000, 0),
              ("b", study_value('style_a_manuscript_core.l109c20'), study_value('style_a_manuscript_core.l109c49'), "volume_um3", (0, 300, 600, 900, study_value('style_a_manuscript_core.l109c110')), 1, 0),
              ("c", study_value('style_a_manuscript_core.l110c20'), study_value('style_a_manuscript_core.l110c46'), "sphericity", (.60, .65, .70, .75, .80), 1, 3))
    p.text(3, 4, study_value('style_a_manuscript_core.l111c17'), bold=True)
    for j, (key, name, unit, feat, ticks, factor, _) in enumerate(panels):
        x = 24 + 52 * j
        p.panel(x,4,key,name)
        p.text(x,10,unit,color=LABEL)
        if j == 0:
            p.text(3, 10, study_value('style_a_manuscript_core.l117c26'), color=LABEL)
        x0, x1 = x, x+44
        for k, week in enumerate(WEEKS):
            y = 21 + 9*k
            if j == 0:
                p.text(3,y,(f'{week}' + study_value('style_a_manuscript_core.l122c27part1')))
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
    for x, species, (shape, face, edge) in zip((24, 76, 128), (study_value('style_a_manuscript_core.l133c63'),study_value('style_a_manuscript_core.l133c77'),study_value('style_a_manuscript_core.l133c93')), CHANNEL_SYMBOLS):
        p.mark(x,66,shape,face,edge=edge)
        p.text(x+3,66,species)
    p.line(3,71,177,71,color=GUIDE)
    p.text(3,76,study_value('style_a_manuscript_core.l137c16'),bold=True)
    p.text(3,82,study_value('style_a_manuscript_core.l138c16'),color=LABEL)
    for x, label in zip((75,119,175), (study_value('style_a_manuscript_core.l139c39'),study_value('style_a_manuscript_core.l139c73'),study_value('style_a_manuscript_core.l139c96'))):
        p.text(x,82,label,align="right",color=LABEL)
    for k, species in enumerate(MARKERS):
        y=88+k*6
        p.text(3,y,species)
        for x, (_, _, _, feat, _, _, digits) in zip((75,119,175), panels):
            v = data[feat][species]
            p.text(x,y,f"{dec(median(v),digits)} ({dec(min(v),digits)}–{dec(max(v),digits)})",align="right")
    p.line(3,105,177,105,color=GUIDE)
    values = " / ".join(dec(survey[w][2],5) for w in WEEKS)
    p.text(3,111,(study_value('style_a_manuscript_core.l149c17part0') + f'{values}' + study_value('style_a_manuscript_core.l149c17part2')),color=LABEL)
    p.text(3,117,study_value('style_a_manuscript_core.l150c17'),color=LABEL)
    p.text(3,123,study_value('style_a_manuscript_core.l151c17'),color=LABEL)
    return p.fig
