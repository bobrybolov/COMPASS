"""Draw the four leave-one-mouse-out tests of DAPI and NeuN profiles."""
from study_inputs import study_value
from collections import Counter, defaultdict
from statistics import median

from matplotlib.patches import Rectangle

from plot_four_three_z_20261128 import (
    HIGHLIGHT, INK, LIGHT, MUTED, RULE, TEAL, WEEKS, label, line, marker, new_page,
    records, save,
)


STEM = "F04_group_profile_transfer"
MISSING = "#ECEFEE"
ABSENT = "#9CA9A8"
AMBER = "#C79552"
DARK_AMBER = "#875D31"
WIDTH = 510


def mouse_rows(rows):
    keyed = {int(row["week"]): row for row in rows}
    if set(keyed) != set(WEEKS) or len(rows) != study_value('plot_group_profile_transfer.l23c48'):
        raise ValueError("Expected one independent test for each of the four mice")
    return [keyed[week] for week in WEEKS]


def number(n):
    return f"{int(n):,}".replace(",", " ")


def rfloat(x, digits=1):
    return f"{float(x):.{digits}f}".replace(".", ",")


def mouse(ax, y, row):
    label(ax, 12, y, (f"{row['week']}" + study_value('plot_group_profile_transfer.l37c21part1')), 8.15, bold=True)


def panel_title(ax, y, letter, title):
    label(ax, 12, y, letter, 10.2, bold=True, color=HIGHLIGHT)
    label(ax, 28, y, title, 10.2, bold=True)


def patch(ax, x, y, width, height, face, *, edge="none", hatch=None, z=2):
    ax.add_patch(Rectangle((x, y), width, height, linewidth=.5, facecolor=face,
                           edgecolor=edge, hatch=hatch, zorder=z))


def dapi_primary():
    rows = mouse_rows([r for r in records("four_lomo_dapi", "folds.csv")
                       if r["variant"] == "primary" and r["domain"] == "all"])
    for row in rows:
        assigned, total = int(row["assigned"]), int(row["eligible"])
        if assigned + int(row["outside_range"]) + int(row["low_posterior"]) != total:
            raise ValueError("DAPI assignment states no longer partition the eligible nuclei")
        if not (0 < int(row["train_leader_n"]) <= int(row["train_n"])
                and 0 <= int(row["test_leader_n"]) <= assigned):
            raise ValueError("Invalid denominator for the most frequent training component")
    objects = records("four_lomo_dapi", "assignments.csv")
    for r in rows:
        for sample, prefix in (("train","train"),("test","test")):
            group = [o for o in objects if o["week"]==r["week"] and o["variant"]=="primary" and o["sample"]==sample]
            counts = Counter(o["component"] for o in group if o["component"])
            if counts[r["train_leader"]]!=int(r[prefix+"_leader_n"]) or max(counts.values())!=int(r[prefix+"_leader_n"]):
                raise ValueError("The results shown for the leading DAPI component have changed")
            if r["physical_component"]:
                selected=[o for o in group if o["component"]==r["physical_component"]]
                if len(selected)!=int(r[prefix+"_physical_n"]):
                    raise ValueError("DAPI morphology counts do not agree with object assignments")
                for key in ("volume_um3","axis_ratio_L1_L2","acquired_Z"):
                    if median(float(o[key]) for o in selected)!=float(r[prefix+"_physical_"+key]):
                        raise ValueError("The plotted physical profile does not match the archived nucleus-level data")
    return rows


def dapi_leader(ax, rows):
    panel_title(ax, 53, study_value('plot_group_profile_transfer.l78c24'), study_value('plot_group_profile_transfer.l78c30'))
    label(ax, 12, 69, study_value('plot_group_profile_transfer.l79c22'), 8.0)
    marker(ax, 17, 87, "o", "white", TEAL, 5.0)
    label(ax, 25, 87, study_value('plot_group_profile_transfer.l81c22'), 7.9)
    marker(ax, 199, 87, "D", TEAL, TEAL, 4.3)
    label(ax, 207, 87, study_value('plot_group_profile_transfer.l83c23'), 7.9)
    label(ax, 12, 109, study_value('plot_group_profile_transfer.l84c23'), 7.85, bold=True)
    label(ax, 75, 105, study_value('plot_group_profile_transfer.l85c23'), 8, bold=True)
    x0, x1 = 76, 221
    for tick in (0, 25, 50, 75, 100):
        x = x0 + (x1-x0)*tick/100
        label(ax, x, 120, str(tick), 7.1, color=MUTED, ha="center")
        line(ax, x, x, 128, 210)
    for x, h, sub in ((267, study_value('plot_group_profile_transfer.l91c28'), study_value('plot_group_profile_transfer.l91c48')),
                      (347, study_value('plot_group_profile_transfer.l92c28'), study_value('plot_group_profile_transfer.l92c48')),
                      (444, study_value('plot_group_profile_transfer.l93c28'), study_value('plot_group_profile_transfer.l93c57'))):
        label(ax, x, 105, h, 7.85, bold=True, ha="center")
        label(ax, x, 120, sub, 7.3, ha="center", color=MUTED)
    for j,r in enumerate(rows):
        y = 140 + 21*j
        mouse(ax,y,r)
        tr,tn,te,en,assigned = (int(r[k]) for k in
                                ("train_leader_n", "train_n", "test_leader_n", "eligible", "assigned"))
        first, second = [x0+(x1-x0)*v for v in (tr/tn,te/en)]
        line(ax, first, second, y-2.5, y+2.5, TEAL, .9)
        marker(ax, first, y-2.5, "o", "white", TEAL, 5.2)
        marker(ax, second, y+2.5, "D", TEAL, TEAL, 4.5)
        for x, a, b in ((267,tr,tn),(347,te,en),(444,assigned,en)):
            label(ax, x, y, f"{number(a)} / {number(b)}", 8.3, ha="center")
    line(ax, 12, 498, 218, 218)


def dapi_geometry(ax, rows):
    panel_title(ax, 234, study_value('plot_group_profile_transfer.l111c25'), study_value('plot_group_profile_transfer.l111c31'))
    label(ax, 12, 250, study_value('plot_group_profile_transfer.l112c23'), 7.6)
    label(ax, 12, 266, study_value('plot_group_profile_transfer.l113c23'), 7.75, color=MUTED)
    for x, title, sub in ((12, study_value('plot_group_profile_transfer.l114c31'), ""), (104, study_value('plot_group_profile_transfer.l114c54'), study_value('plot_group_profile_transfer.l114c87')),
                          (study_value('plot_group_profile_transfer.l115c27'), study_value('plot_group_profile_transfer.l115c32'), study_value('plot_group_profile_transfer.l115c56')),
                          (302, study_value('plot_group_profile_transfer.l116c32'), study_value('plot_group_profile_transfer.l116c60')),
                          (429, study_value('plot_group_profile_transfer.l117c32'), study_value('plot_group_profile_transfer.l117c59'))):
        ha = "left" if x==study_value('plot_group_profile_transfer.l118c26') else "center"
        label(ax,x,287,title,8.1,bold=True,ha=ha)
        if sub:
            label(ax,x,301,sub,7.45,color=MUTED,ha=ha)
    for j,r in enumerate(rows):
        y=317+17*j
        mouse(ax, y, r)
        label(ax,104,y,r["components"],8.2,ha="center")
        if r["physical_component"] in ("", "NA", "None"):
            reason = {"AMBIGUOUS_AXIS_MINIMA": study_value('plot_group_profile_transfer.l127c47'),
                      "NO_THREE_PLANE_COMPONENT": study_value('plot_group_profile_transfer.l128c50'),
                      "NO_DISTINCT_COMPONENT": study_value('plot_group_profile_transfer.l129c47')}[r["physical_status"]]
            label(ax,154,y,reason,7.9,color=MUTED)
            continue
        n1,n2 = int(r["train_physical_n"]), int(r["physical_n"])
        for x,feat,digits in ((study_value('plot_group_profile_transfer.l133c31'),"volume_um3",0),(302,"axis_ratio_L1_L2",2)):
            original = rfloat(r["train_physical_"+feat],digits)
            validated = rfloat(r["test_physical_"+feat],digits) if n2 else "—"
            label(ax,x,y,original+" → "+validated,8.3,ha="center")
        label(ax,429,y,number(n1)+" → "+number(n2),8.3,ha="center")
    special, = [r for r in records("four_lomo_dapi", "folds.csv") if r["variant"] == "fixed_dose"
                 and r["week"]=="4" and r["domain"]=="all"]
    original=rows[1]
    label(ax,12,385,(study_value('plot_group_profile_transfer.l141c20part0') + f"{original['train_per_mouse']}" + study_value('plot_group_profile_transfer.l141c20part2') + f"{special['train_per_mouse']}" + study_value('plot_group_profile_transfer.l141c20part4')),7.7)
    label(ax,12,398,(study_value('plot_group_profile_transfer.l142c20part0') + f"{original['components']}" + study_value('plot_group_profile_transfer.l142c20part2') + f"{special['components']}" + study_value('plot_group_profile_transfer.l142c20part4') + f"{special['physical_n']}" + '/' + f"{special['eligible']}" + study_value('plot_group_profile_transfer.l142c20part8') + f"{special['test_leader_rank']}" + study_value('plot_group_profile_transfer.l142c20part10')),7.7)
    line(ax,12,498,408,408)


def neun_numbers():
    rows=mouse_rows(records("four_lomo_neun"))
    for r in rows:
        total, measurable = (int(r[k]) for k in ("morphology","measurable"))
        for route in ("strict","local"):
            eligible,assigned = (int(r[route+"_"+k]) for k in ("eligible","assigned"))
            if not 0 <= assigned <= eligible <= measurable <= total:
                raise ValueError(f"NeuN assignment counts and coverage disagree for {r['week']}/{route}")
        if int(r["local_shared_assigned"])+int(r["local_new_assigned"]) != int(r["local_assigned"]):
            raise ValueError("Unreconciled local assignments across acquisition modes")
    return rows


def stacked(ax, x, y, total, eligible, assigned):
    w=92
    patch(ax,x,y-3.8,w,7.6,MISSING,edge=ABSENT)
    if eligible and total:
        patch(ax,x,y-3.8,eligible/total*w,7.6,"#F3E2C9",edge=DARK_AMBER,hatch="////")
    if assigned and total:
        patch(ax,x,y-3.8,assigned/total*w,7.6,TEAL)
    label(ax,x+w+4,y,f"{number(assigned)} / {number(eligible)}" if eligible else study_value('plot_group_profile_transfer.l166c81'),7.9,color=INK if eligible else MUTED)


def neun_coverage(ax, rows):
    panel_title(ax,423,study_value('plot_group_profile_transfer.l170c23'),study_value('plot_group_profile_transfer.l170c28'))
    label(ax,12,437,study_value('plot_group_profile_transfer.l171c20'),7.7)
    for x,face,edge,hatch,cap in (
            (12,TEAL,TEAL,None,study_value('plot_group_profile_transfer.l173c31')),
            (146,"#F3E2C9",DARK_AMBER,"////",study_value('plot_group_profile_transfer.l174c45')),
            (356,MISSING,ABSENT,None,study_value('plot_group_profile_transfer.l175c37'))):
        patch(ax,x,446,9,7,face,edge=edge,hatch=hatch)
        label(ax,x+14,449.5,cap,7.65)
    label(ax,12,474,study_value('plot_group_profile_transfer.l178c20'),7.85,bold=True)
    for x, cap,sub in ((68,study_value('plot_group_profile_transfer.l179c27'),study_value('plot_group_profile_transfer.l179c46')),(108,study_value('plot_group_profile_transfer.l179c70'),study_value('plot_group_profile_transfer.l179c121')),
                      (308,study_value('plot_group_profile_transfer.l180c27'),study_value('plot_group_profile_transfer.l180c69'))):
        ha="center" if x==study_value('plot_group_profile_transfer.l181c26') else "left"
        label(ax,x,470,cap,8,bold=True,ha=ha)
        label(ax,x,484,sub,7.35,color=MUTED,ha=ha)
    for j,r in enumerate(rows):
        y=505+20*j
        mouse(ax,y,r)
        total=int(r["morphology"])
        label(ax,68,y,number(total),8.1,ha="center")
        for x,route in ((108,"strict"),(308,"local")):
            stacked(ax,x,y,total,int(r[route+"_eligible"]),int(r[route+"_assigned"]))
    label(ax,12,587,study_value('plot_group_profile_transfer.l191c20'),7.8)
    label(ax,12,599,study_value('plot_group_profile_transfer.l192c20'),7.7,color=MUTED)
    line(ax,12,498,611,611)


def neun_profiles(ax, rows):
    panel_title(ax,629,study_value('plot_group_profile_transfer.l197c23'),study_value('plot_group_profile_transfer.l197c28'))
    label(ax,12,645,study_value('plot_group_profile_transfer.l198c20'),7.65)
    comp = defaultdict(list)
    objects = records("four_lomo_neun","objects.csv")
    for r in records("four_lomo_neun", "components.csv"):
        comp[int(r["week"]),r["domain"],r["profile"]].append((int(r["component"]),int(r["n"])))
    roles=(("shallow_dim",161,study_value('plot_group_profile_transfer.l203c30')),("shallow_bright",292,study_value('plot_group_profile_transfer.l203c82')),("deep_large",433,study_value('plot_group_profile_transfer.l203c130')))
    label(ax,12,666,study_value('plot_group_profile_transfer.l204c20'),8,bold=True)
    label(ax,73,666,"K",8,bold=True,ha="center")
    for _,x,name in roles:
        label(ax,x,666,name,8.1,bold=True,ha="center")
    for i,r in enumerate(rows):
        w=int(r["week"]); y=685+i*17
        mouse(ax,y,r)
        label(ax,73,y,r["components"],8.2,ha="center")
        for route in ("strict", "local"):
            assigned=sum(n for role,_,_ in roles for _,n in comp[w,route,role])
            raw=[o for o in objects if int(o["week"])==w]
            rank_count=sum(bool(o[route+"_rank"]) for o in raw)
            object_count=Counter(o[route+"_component"] for o in raw if o[route+"_component"])
            plotted={str(k):n for role,_,_ in roles for k,n in comp[w,route,role]}
            if (len(raw)!=int(r["morphology"]) or rank_count!=int(r[route+"_eligible"])
                    or any(object_count[k]!=n for k,n in plotted.items())):
                raise ValueError("NeuN panel does not reproduce object-level denominators or counts")
            if assigned!=int(r[route+"_assigned"]):
                raise ValueError("Displayed NeuN profile classes no longer cover every assignment")
        for role,x,_ in roles:
            train=sorted(comp[w,"train",role])
            if not train:
                label(ax,x,y,study_value('plot_group_profile_transfer.l226c29'),7.55,color=MUTED,ha="center")
                continue
            out=[]
            for route in ("strict", "local"):
                picks=sorted(comp[w,route,role])
                if [k for k,_ in train] != [k for k,_ in picks]:
                    raise ValueError("Model-test component correspondence differs")
                out.append("+".join(number(n) for _,n in picks) if int(r[route+"_eligible"]) else study_value('plot_group_profile_transfer.l233c98'))
            label(ax,x,y,"   |   ".join(out),8.25,ha="center")
    label(ax,12,752,study_value('plot_group_profile_transfer.l235c20'),7.6,color=MUTED)
    small, = [r for r in records("four_lomo_neun","fixed_size_sensitivity.csv")
              if r["week"]=="4" and r["domain"]=="local" and r["profile"]=="deep_large"]
    train, = [r for r in records("four_lomo_neun","fixed_size_sensitivity.csv")
              if r["week"]=="4" and r["domain"]=="train" and r["profile"]=="deep_large"]
    before = rows[1]
    original_count, = [n for _,n in comp[study_value('plot_group_profile_transfer.l241c41'),"local","deep_large"]]
    label(ax,12,766,(study_value('plot_group_profile_transfer.l242c20part0') + f"{before['train_per_mouse']}" + study_value('plot_group_profile_transfer.l242c20part2') + f"{small['train_per_mouse']}" + study_value('plot_group_profile_transfer.l242c20part4')),7.6)
    label(ax,12,778,(study_value('plot_group_profile_transfer.l243c20part0') + f"{small['n']}" + '/' + f"{small['eligible']}" + study_value('plot_group_profile_transfer.l243c20part4') + f'{original_count}' + '/' + f"{before['local_eligible']}" + study_value('plot_group_profile_transfer.l243c20part8') + f"{rfloat(small['acquired_Z'], 0)}" + study_value('plot_group_profile_transfer.l243c20part10') + f"{rfloat(train['acquired_Z'], 0)}" + study_value('plot_group_profile_transfer.l243c20part12')),7.6)


def render():
    dapi=dapi_primary(); neun=neun_numbers()
    fig,ax=new_page(789,STEM)
    title=study_value('plot_group_profile_transfer.l249c10')
    label(ax,12,16,title,13.1,bold=True)
    label(ax,12,33,study_value('plot_group_profile_transfer.l251c19'),7.9,color=MUTED)
    dapi_leader(ax,dapi)
    dapi_geometry(ax,dapi)
    neun_coverage(ax,neun)
    neun_profiles(ax,neun)
    return fig,title


if __name__=="__main__":
    save(render,STEM)
