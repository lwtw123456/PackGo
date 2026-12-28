"""Draw a mask, round-trip it through PNG and check its geometry."""
import argparse
from pathlib import Path

import cv2
import numpy as np


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report requires an absolute path')

    mask = np.zeros((32, 48), dtype=np.uint8)
    cv2.rectangle(mask, (5, 7), (20, 16), 255, thickness=-1)
    ok, encoded = cv2.imencode('.png', mask)
    if not ok:
        raise RuntimeError('PNG encoding failed')
    decoded = cv2.imdecode(encoded, cv2.IMREAD_GRAYSCALE)
    np.testing.assert_array_equal(decoded, mask)
    if cv2.boundingRect(decoded) != (5, 7, 16, 10) or cv2.countNonZero(decoded) != 160:
        raise AssertionError('unexpected mask geometry')

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text('{"opencv":"pass"}', encoding='utf-8')


if __name__ == '__main__':
    main()
