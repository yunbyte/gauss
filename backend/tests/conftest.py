"""测试环境准备：把数据目录指到一次性临时目录，避免污染真实 data/。

必须在任何 app.* 导入之前执行，store.db 在导入时读取 GAUSS_DATA。
"""

import os
import tempfile

os.environ.setdefault("GAUSS_DATA", tempfile.mkdtemp(prefix="gauss-test-data-"))
