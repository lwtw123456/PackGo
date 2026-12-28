"""Run an embedded ONNX graph with the CPU execution provider."""
import argparse
from pathlib import Path

import numpy as np
import onnxruntime as ort


# Serialized ModelProto: IR 7, opset 11, y = Relu(x), both tensors float32[3].
# The session accepts bytes directly; no model file or ONNX builder is needed.
MODEL = bytes.fromhex(
    '08 07 3a 36'
    ' 0a 0c 0a 01 78 12 01 79 22 04 52 65 6c 75'  # Relu node
    ' 12 04 74 65 73 74'                            # graph name: test
    ' 5a 0f 0a 01 78 12 0a 0a 08 08 01 12 04 0a 02 08 03'  # x
    ' 62 0f 0a 01 79 12 0a 0a 08 08 01 12 04 0a 02 08 03'  # y
    ' 42 02 10 0b'
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    if not args.report.is_absolute():
        parser.error('--report requires an absolute path')

    session = ort.InferenceSession(MODEL, providers=['CPUExecutionProvider'])
    inputs = np.array([-2., 0., 3.5], dtype=np.float32)
    output, = session.run(['y'], {'x': inputs})
    np.testing.assert_array_equal(output, [0., 0., 3.5])

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text('{"onnxruntime":"pass"}', encoding='utf-8')


if __name__ == '__main__':
    main()
