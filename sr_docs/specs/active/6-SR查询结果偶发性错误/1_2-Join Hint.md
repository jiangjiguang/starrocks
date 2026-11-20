# 简介
- 针对多表关联查询，优化器一般会主动选择最优的 Join 执行方式。
- 在特殊情况下，也可以使用 Join Hint 显式地向优化器建议 Join 执行方式、以及禁用 Join Reorder
- Join Hint 支持的 Join 执行方式有 Shuffle Join、Broadcast Join、Bucket Shuffle Join 和 Colocate Join

# 语法
```text
... JOIN { [BROADCAST] | [SHUFFLE] | [BUCKET] | [COLOCATE] | [UNREORDER]} ...

select k1 
from t1 join [SHUFFLE] t2 
on t1.k1 = t2.k2 
group by t2.k2;
```