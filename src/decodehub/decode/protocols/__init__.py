"""协议模块根（ADR-012/026）：一协议一目录，目录自描述即被发现。

发现由 decode/plugins.py 扫描本包的子包并读取各包 ``PLUGIN`` 描述符完成——
此处不做任何手工登记。新增协议 = 新建子目录（decode/encode/binding/present/
events/payload/README 按需），本文件零改动。
"""
