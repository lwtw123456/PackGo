"""Check SciPy's native linear algebra and special functions."""
import argparse
from pathlib import Path

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.special import expit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report requires an absolute path')

    factor = cho_factor(np.array([[4., 2.], [2., 3.]]), lower=True)
    weights = cho_solve(factor, np.array([2., -1.]))
    np.testing.assert_allclose(weights, [1., -1.], rtol=1e-12)
    probabilities = expit(weights * np.log(3.))
    np.testing.assert_allclose(probabilities, [0.75, 0.25], rtol=1e-12)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text('{"scipy":"pass"}', encoding='utf-8')


if __name__ == '__main__':
    main()
