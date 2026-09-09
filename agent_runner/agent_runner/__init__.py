"""HappyClaw Agent Runner（子进程 / 容器执行体）。

约束：
    * 可被主服务以 `python -m agent_runner` 方式拉起（Host 模式）
    * 可被打包进容器镜像，由 entrypoint 调用（Container 模式）
    * 只通过 shared.protocol 定义的 ContainerInput / ContainerOutput 与主服务交互
"""

__version__ = "0.1.0"
