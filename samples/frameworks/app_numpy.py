"""Solve a small linear system using NumPy's LAPACK backend."""
import argparse
from pathlib import Path

import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report requires an absolute path')

    matrix = np.array([[3., 1.], [1., 2.]])
    target = np.array([9., 8.])
    solution = np.linalg.solve(matrix, target)
    np.testing.assert_allclose(solution, [2., 3.], rtol=1e-12)
    np.testing.assert_allclose(matrix @ solution, target, rtol=1e-12)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text('{"numpy":"pass"}', encoding='utf-8')


if __name__ == '__main__':
    main()
