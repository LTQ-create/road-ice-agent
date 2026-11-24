Method notes (verified 2026-11-24 via arXiv pages fetched with webReader; all claims below appear in the fetched abstracts):

1. Adaptive Conformal Inference (ACI)
   Gibbs & Candès 2021, "Adaptive Conformal Inference Under Distribution Shift", arXiv:2106.00170.
   Online coverage under arbitrary distribution shift by continuously re-estimating a single
   varying parameter; the update steps the quantile level after each observation.

2. ACI limits and extensions relevant to our controller design
   Vaze 2026, "Simultaneous Coverage and Efficiency Guarantee in Online Conformal Prediction",
   arXiv:2607.26577. States ACI guarantees control only the *signed* long-run coverage error
   (persistent one-sided miscoverage can be masked), and identifies the standard ACI update as
   projected online gradient descent on the pinball loss; proposes a sliding-window quantile
   tracker and a partitioned (covariate-dependent) ACI.

3. Covariate-conditional online calibration can hurt
   Sharma et al. 2026, "When Does Risk-Controlled Throughput Forecasting Actually Control Risk?",
   arXiv:2611.06307. Reproduction study: the online part of group-conditional recalibration
   replicates (tracks the budget within 1%), but the group-conditional part is worse than not
   conditioning on three of four datasets; also finds static conformal calibration only shifts
   the operating point while online calibration improves AUPRC by up to 51%.
   -> Mirrors our finding: per-station conditioning hurt, global online adaptation helped.

4. Pooled vs group calibration can rank oppositely
   You et al. 2026, "Missingness-Aware Conformal Prediction Under Cross-Hospital Distribution
   Shift", arXiv:2609.30781. Pooled calibration reweights sites through a covariance between
   group shares and coverage errors; pooled and within-group evaluations can rank calibration
   methods oppositely even without sampling noise (Mondrian calibration used within groups).
   -> Justifies reporting both pooled and per-station operating points.

5. Quantile tracking under dependence
   Li, Lei & Wu 2026, "Directional Bias in Quantile SGD and Score-Inversion Inference under
   Dependence", arXiv:2611.28367. Quantile SGD / ACI-style updates on serially dependent inputs
   carry a directional bias; fixed-candidate testing keeps the score centered.
   -> Our scores are serially dependent (rolling 30-min windows); treat ACI rate guarantees as
   approximate.

6. Road-surface temperature probabilistic post-processing (domain baseline)
   Kirkwood, Economou, Odbert & Pugeault 2020, "A framework for probabilistic weather forecast
   post-processing across models and lead times using machine learning", Phil. Trans. R. Soc. A,
   arXiv:2005.06613. Quantile Regression Forests learn NWP error profiles for road surface
   temperature, quantile-averaged across models into calibrated predictive distributions.
   -> Domain precedent for quantile-based calibration on road temperature.

7. Weighted conformal under covariate shift (Indiana transfer, future line)
   Tibshirani, Barber, Candès & Ramdas 2019, "Conformal Prediction Under Covariate Shift",
   arXiv:1904.06019 (abstract page fetched and verified directly: reweights calibration scores
   by the likelihood ratio between test and training covariate distributions, estimable from
   unlabeled test covariates).

Local RoadSurf citations (from .cache/roadsurf-upstream README, not re-verified online):
   Karsisto 2024, RoadSurf 1.1, Geosci. Model Dev. 17, 4837-4853, doi:10.5194/gmd-17-4837-2024.
   Crevier & Delage 2001, METRo, J. Applied Meteorology 40(11), 2026-2037.
