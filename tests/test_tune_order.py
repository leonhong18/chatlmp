"""A tune's run id follows its parameters' order: the optimiser's vector is laid out in that order (`tune.Tuner.names`),
so Powell or Nelder-Mead walk another path when it changes, while canonical JSON sorts the keys and gave both specs
one id, the second answered from the first's job. A sweep's id already takes the order (`scale._hash_extra`)."""
from chatlmp.agent import jobs
from chatlmp.agent.ops import get, validate


def _id(**kw) -> str:
    spec = {"name": "order", "case": "ieee118", "command": "dc", "method": "Powell",
            "edits": [{"op": "branch_impedance", "branch": 5, "x_scale": "$a"},
                      {"op": "load_scale", "area": 1, "factor": "$b"}],
            "parameters": {"a": {"bounds": [0.5, 2], "x0": 1}, "b": {"bounds": [0.9, 1.1], "x0": 1}},
            "objective": {"match": [{"metric": "branch.p[5]", "target": 10}]}, **kw}
    return jobs.job_id(get("tune.run"), validate(get("tune.run"), {"spec": spec}))


def test_parameters_in_another_order_are_another_tune(ieee118):
    flipped = _id(parameters={"b": {"bounds": [0.9, 1.1], "x0": 1}, "a": {"bounds": [0.5, 2], "x0": 1}})
    assert flipped != _id()
    assert _id() == _id()
