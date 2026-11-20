# Cache预热
## 设置TTL
- 在Analyzer阶段 解析出来 ttl DataCacheSelectStatement
![img.png](img.png)
## cache select获取不到hint
- HintCollector没有实现 StarRocksBaseVisitor类中的 visitDataCacheSelectStatement(StarRocksParser.DataCacheSelectStatementContext ctx) 方法，所以就没有访问extractHintToRight方法，就没有从tokenStream的HINT_CHANNEL = 2 的channel 获取hint

## PROPERTIES解析原理
- dataCacheSelectStatement 规则包含 properties 规则
- querySpecification 规则不包含 properties 规则
- 与 HintCollector 一样，AstBuilder同样继承了StarRocksBaseVisitor类
- 与 HintCollector 不同的是，AstBuilder实现了 public ParseNode visitDataCacheSelectStatement(StarRocksParser.DataCacheSelectStatementContext ctx)方法，在该方法中对properties进行了解析

![img_1.png](img_1.png)
- 最终形成的StatementBase如下图所示
![img_2.png](img_2.png)

## Analyzer解析
- 代码在DataCacheStmtAnalyzer类中 visitDataCacheSelectStatement方法
- 下面主要看Analyzer.analyze(queryStatement, context);的逻辑

# SQL查询解析hint
## select 获取hint的流程
- 主要代码在 HintCollector类中 visitQuerySpecification方法中
![img_3.png](img_3.png)
- 从下面代码可见，tokenStream 会从HINT_CHANNEL=2中，获取hint相关的token
![img_4.png](img_4.png)
- 从下面可见，已经获取到了hint
![img_5.png](img_5.png)
# TestRule
## querySpecification
![img_6.png](img_6.png)
## dataCacheSelectStatement
![img_7.png](img_7.png)