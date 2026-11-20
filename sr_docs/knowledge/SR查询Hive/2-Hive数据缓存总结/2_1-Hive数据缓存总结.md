# 问题描述
- 标签在使用SR on Hive的过程中，会偶发性的查不到数据
- 经过初步排查发现，FE根本就没有向BE发送fragments，怀疑与Data Cache的缓存相关
- 而Data Cache比较复杂，故而对其进行梳理，以解决SR on Hive的查询结果不对的问题