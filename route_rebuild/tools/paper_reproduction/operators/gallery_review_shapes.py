"""Verified shape, brightness and localization notes for the figure review."""
from study_inputs import study_value

DAPI = "07_tables/data/four_dapi_three_z_20261128/"
XY = "07_tables/data/four_neun_xy_sections/"
REFIT = "07_tables/data/four_neun_z_ablation/"
LOCAL = study_value('gallery_review_shapes.l6c8')
RADIAL = "07_tables/data/four_th_neun_radial/"

NOTES = [
    ((3,), "F06_group_dapi_brightness_3z", study_value('gallery_review_shapes.l10c43'),
     study_value('gallery_review_shapes.l11c5'),
     [DAPI+"animal.csv", DAPI+"leave_one_czi_out.csv", DAPI+"receipt.json"]),
    ((4,), "F06_group_dapi_brightness_3z", study_value('gallery_review_shapes.l13c43'),
     study_value('gallery_review_shapes.l14c5'),
     [DAPI+"animal.csv", DAPI+"leave_one_czi_out.csv", DAPI+"group.csv"]),
    ((9,), "F04_group_neun_xy_ablation", study_value('gallery_review_shapes.l16c41'),
     study_value('gallery_review_shapes.l17c5'),
     [XY+"animal.csv", XY+"receipt.json"]),
    ((9,), "F04_group_neun_xy_ablation", study_value('gallery_review_shapes.l19c41'),
     study_value('gallery_review_shapes.l20c5'),
     [REFIT+"animal.csv", REFIT+"exploratory_xy_pair.csv"]),
    ((10,), "F06_group_fluorescence", study_value('gallery_review_shapes.l22c38'),
     study_value('gallery_review_shapes.l23c5'),
     [LOCAL+"animal-concordance.csv", LOCAL+"czi-concordance.csv", LOCAL+"receipt.json"]),
    ((11,), "F02_group_th_neun_radial", study_value('gallery_review_shapes.l25c40'),
     study_value('gallery_review_shapes.l26c5'),
     [RADIAL+"animal.csv", RADIAL+"receipt_compare.json"]),
    ((16,), study_value('gallery_review_shapes.l28c12'), study_value('gallery_review_shapes.l28c54'),
     study_value('gallery_review_shapes.l29c5'),
     [LOCAL+"animal-concordance.csv", LOCAL+"czi-concordance.csv", LOCAL+"receipt.json"]),
]
