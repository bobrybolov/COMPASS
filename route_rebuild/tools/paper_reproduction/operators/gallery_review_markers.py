"Study-dependent module description is in the Dataset."
from study_inputs import study_value

DENSITY = study_value('gallery_review_markers.l3c10')
SHAPE = "07_tables/data/four_measurement_synthesis_20261128/physical-shape.csv"
COHORT = "07_tables/data/four_control_replicates_20261128.csv"
ASSOCIATIONS = study_value('gallery_review_markers.l6c15')
SPATIAL = "03_evidence/FOUR_SPATIAL_BIOLOGY_20261128.md"
DONOR = "07_tables/data/four_donor_density_20261128/"
PROFILES = "07_tables/data/four_dominance_20261128/animal_coverage.csv"

NOTES = [
    (
        (1,), "F03_group_cells", study_value('gallery_review_markers.l13c33'),
        study_value('gallery_review_markers.l14c8'),
        [DENSITY, COHORT],
    ),
    (
        (2,), "F03_group_cells", study_value('gallery_review_markers.l23c33'),
        study_value('gallery_review_markers.l24c8'),
        [SHAPE, COHORT],
    ),
    (
        (5,), "F02_group_associations", study_value('gallery_review_markers.l33c40'),
        study_value('gallery_review_markers.l34c8'),
        [ASSOCIATIONS, SPATIAL, COHORT],
    ),
    (
        (6,), "F02_group_associations", study_value('gallery_review_markers.l43c40'),
        study_value('gallery_review_markers.l44c8'),
        [ASSOCIATIONS, SPATIAL],
    ),
    (
        (7,), "F03_results_animals_20261128", study_value('gallery_review_markers.l53c46'),
        study_value('gallery_review_markers.l54c8'),
        [SHAPE, COHORT],
    ),
    (
        (8,), "F03_group_donor_density", study_value('gallery_review_markers.l65c41'),
        study_value('gallery_review_markers.l66c8'),
        [DONOR + "animal.csv", DONOR + "group.csv", DENSITY],
    ),
    (
        (12,), "F06_results_cohort_20261128", study_value('gallery_review_markers.l75c46'),
        study_value('gallery_review_markers.l76c8'),
        [DENSITY, COHORT],
    ),
    (
        (13,), "F06_results_cohort_20261128", study_value('gallery_review_markers.l83c46'),
        study_value('gallery_review_markers.l84c8'),
        [PROFILES, "07_tables/data/four_dominance_20261128/animal_components.csv", COHORT],
    ),
    (
        (14,), "F06_results_cohort_20261128", study_value('gallery_review_markers.l93c46'),
        study_value('gallery_review_markers.l94c8'),
        [ASSOCIATIONS, SPATIAL, COHORT],
    ),
    (
        (15,), "F06_results_summary_20261128", study_value('gallery_review_markers.l101c47'),
        study_value('gallery_review_markers.l102c8'),
        [ASSOCIATIONS, COHORT, SPATIAL],
    ),
]
