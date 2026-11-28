"Study-dependent module description is in the Dataset."
from study_inputs import study_value

NOTES = [
    (
        (17,),
        "four_windows_native",
        study_value('gallery_review_technical.l7c8'),
        study_value('gallery_review_technical.l8c8'),
        [
            "07_tables/data/four_window_photometry/gain-summary.csv",
            study_value('gallery_review_technical.l18c12'),
            "07_tables/data/four_technical_extent_verification.json",
        ],
    ),
    (
        (18,),
        "F01_z_window_6w",
        study_value('gallery_review_technical.l25c8'),
        study_value('gallery_review_technical.l26c8'),
        [
            "06_figures/TWO_PROJECT_TECHNICAL_PANELS_20261125.md",
            "03_evidence/compass_scene_windows.tsv",
            "07_tables/data/four_window_photometry/gains.csv",
        ],
    ),
    (
        (19,),
        study_value('gallery_review_technical.l41c8'),
        study_value('gallery_review_technical.l42c8'),
        study_value('gallery_review_technical.l43c8'),
        [
            "03_evidence/POOLED_TRAIN_CHECK_20261125.md",
            "07_tables/data/four_technical_pooled_pair_fields.csv",
            "07_tables/data/four_technical_server_20261127_v2/check/metric_summary.csv",
            "07_tables/data/four_technical_server_20261127_v2/check/model_exposure.csv",
        ],
    ),
]
