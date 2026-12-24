from hashlib import sha256
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from prepared_edge import read_prepared
from preflight_edge import check_pipeline


def test_pipeline_inputs_and_prepared_bytes_are_fixed(tmp_path):
    check_pipeline(Path(__file__).resolve().parents[2])
    task = tmp_path / 'python'
    task.mkdir()
    bundle = tmp_path / 'edge.approved'
    data = b'export default {};\r\n'
    bundle.write_bytes(data)
    env = dict(RUNNER_TEMP=str(task), EP_PREPARED_PATH=str(bundle), EP_PREPARED_SHA256=sha256(data).hexdigest(), EP_REUSE_EDGE='1')
    assert read_prepared(env, 'update') == {'prepared_edge': data, 'reuse_edge': True}
    assert not read_prepared(dict(env, EP_REUSE_EDGE='0'), 'deploy')['reuse_edge']
    for change in [dict(EP_REUSE_EDGE='yes'), dict(EP_PREPARED_SHA256='0' * 64),dict(EP_PREPARED_PATH=str(task))]:
        with pytest.raises(ValueError):
            read_prepared(dict(env, **change), 'update')
    with pytest.raises(ValueError):
        read_prepared(env, 'deploy')
    bundle.write_bytes(data + b'!')
    with pytest.raises(ValueError):
        read_prepared(env, 'update')
