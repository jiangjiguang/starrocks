# 基本原理
- 在执行Hash Join操作时，在右表生成哈希表的同时，生成一个基于哈希表数据的一个过滤条件，然后下推到左表的ScanNode，这样就能减少probe table的探测次数
- 这样就利用右表生成的过滤条件可以把绝大多数在Join层要过滤的数据，在从磁盘读取数据时过滤掉
- 不使用RF的场景
![img_3.png](img_3.png)
![img_4.png](img_4.png)
![img_5.png](img_5.png)

# RuntimeFilter类型
- IN 就是将一个hashset下推到数据扫描节点。
  - 优点：过滤效果明显
  - 缺点：只适用于 BroadCast，右表超过一定数量就失效
- BloomFilter，就是利用哈希表的数据构造一个 BloomFilter，然后把这个 BloomFilter 下推到查询数据的扫描节点
  - 优点：通用，适用于各种类型、效果也比较好
  - 缺点：配置比较复杂，且计算成本较高
- MinMax，就是个 Range 范围，通过右表数据确定 Range 范围之后，下推给数据扫描节点。
  - 优点：开销小，对数值列效果比较好
  - 缺点：对于非数值列，没优化效果

# RuntimeFilter的模式
## LOCAL
- 构建的Runtime Filter只能在同一个instance（一般是同台机器）上同一个Fragment中使用，即Runtime Filter生产者（构建Filter的HashJoinNode）和消费者（使用RuntimeFilter的ScanNode）在同一个Fragment
- LOCAL RuntimeFilter是根据 部分Bucket 来构建的，不会进行序列化和反序列化的传输
## GLOBAL
- 除满足LOCAL策略的场景外，还可以将Runtime Filter合并后通过网络传输到不同instance上的不同Fragment中使用，比如Runtime Filter生产者和消费者在不同Fragment，比如shuffle join
- 也就是说 GLOBAL RuntimeFilter 是多个 Local RuntimeFilter合并来的
- GLOBAL RuntimeFilter 不仅可以用作 Local RuntimeFilter，还可以经过序列化、反序列化以及网络传输用在不同机器不同的 Fragment中

# RuntimeFilter的适用场景
- 左表大右表小，因为构建 Runtime Filter 是需要承担计算成本的，包括一些内存的开销
- 左右表 Join 出来的结果很少，说明这个 Join 可以过滤掉左表的绝大部分数据

# FAQ
## RF是怎么产生的？
- 是在join操作时，根据右表数据，生成build table 哈希表的同时的同时，生成一个基于哈希表数据的一个过滤条件，这个过滤条件就是RF
## RF在哪儿使用？
- RF下推到左侧树来使用，以下场景均可能用到RF：
  - 读取文件时
  - 读取文件后，生成probe table时
  - EXCHANGE重分布数据时

# 参考文档
- https://github.com/apache/doris/issues/6116


