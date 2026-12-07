"""Makes a copy of Silero VAD for 16 kHz audio with no If nodes, which tract cannot analyse.

Each If is replaced by the branch onnxruntime takes for a 576-sample input at 16 kHz.
"""
import sys
import numpy as np
import onnx
import onnxruntime
from onnx import helper, numpy_helper

src, dst = sys.argv[1], sys.argv[2]
model = onnx.load(src)
graph = model.graph

sr = [i for i in graph.input if i.name == "sr"][0]
graph.input.remove(sr)
graph.initializer.append(numpy_helper.from_array(np.array(16000, dtype=np.int64), "sr"))

feeds = {"input": np.random.default_rng(0).normal(0, 0.1, (1, 576)).astype(np.float32),
         "state": np.zeros((2, 1, 128), dtype=np.float32)}


def condition_values(model, names):
    probe = onnx.ModelProto()
    probe.CopyFrom(model)
    for name in names:
        probe.graph.output.append(helper.make_tensor_value_info(name, onnx.TensorProto.BOOL, None))
    session = onnxruntime.InferenceSession(probe.SerializeToString(), providers=["CPUExecutionProvider"])
    return dict(zip(names, session.run(names, feeds)))


while True:
    ifs = [n for n in graph.node if n.op_type == "If"]
    if not ifs:
        break
    values = condition_values(model, [n.input[0] for n in ifs])
    nodes = []
    for node in graph.node:
        if node.op_type != "If":
            nodes.append(node)
            continue
        taken = "then_branch" if bool(values[node.input[0]]) else "else_branch"
        branch = [a.g for a in node.attribute if a.name == taken][0]
        print(node.name, "->", taken, len(branch.node))
        for initializer in branch.initializer:
            graph.initializer.append(initializer)
        nodes.extend(branch.node)
        for inner, outer in zip(branch.output, node.output):
            nodes.append(helper.make_node("Identity", [inner.name], [outer], name=f"{outer}__inlined"))
    del graph.node[:]
    graph.node.extend(nodes)

onnx.checker.check_model(model)
onnx.save(model, dst)

# The copy must give the same results as the original.
original = onnxruntime.InferenceSession(src, providers=["CPUExecutionProvider"])
copy = onnxruntime.InferenceSession(dst, providers=["CPUExecutionProvider"])
state_a = state_b = np.zeros((2, 1, 128), dtype=np.float32)
rng = np.random.default_rng(1)
worst = 0.0
for _ in range(50):
    x = rng.normal(0, 0.2, (1, 576)).astype(np.float32)
    pa, state_a = original.run(None, {"input": x, "state": state_a, "sr": np.array(16000, dtype=np.int64)})
    pb, state_b = copy.run(None, {"input": x, "state": state_b})
    worst = max(worst, float(np.abs(pa - pb).max()), float(np.abs(state_a - state_b).max()))
print("largest difference", worst)
