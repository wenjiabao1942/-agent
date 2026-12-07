"""Optional protocol boundary. Caller owns LLM client, credentials and call budget."""
import json
from runtime import TrafficTools


def decode_arguments(raw: str) -> dict:
    def pairs(items):
        result={}
        for key,value in items:
            if key in result:
                raise ValueError('重复参数字段')
            result[key]=value
        return result
    def reject_constant(value):
        raise ValueError('不允许NaN或Infinity')
    result=json.loads(raw,object_pairs_hook=pairs,parse_constant=reject_constant)
    if not isinstance(result,dict):
        raise ValueError('工具参数必须是JSON对象')
    return result


def deepseek_tool_result(tools: TrafficTools, tool_call: dict) -> dict:
    """Accept a Chat Completions tool_call dict and return its matching role=tool message."""
    call_id=tool_call.get('id')
    if not isinstance(call_id,str) or not call_id:
        raise ValueError('缺少tool_call_id，不能构造配对结果')
    function=tool_call.get('function',{})
    name=function.get('name')
    if not isinstance(name,str):
        raise ValueError('工具名必须是字符串')
    try:
        args=decode_arguments(function.get('arguments',''))
    except (ValueError,TypeError):
        # Non-object arguments are rejected by the same tool error contract.
        args=None
    result=tools.execute(name,args)
    return {'role':'tool','tool_call_id':call_id,'content':json.dumps(result,ensure_ascii=False,allow_nan=False)}


def anthropic_tool_result(tools: TrafficTools, block: dict) -> dict:
    if not isinstance(block.get('id'),str) or not block['id']:
        raise ValueError('缺少tool_use_id')
    result=tools.execute(block['name'],block.get('input'))
    return {'type':'tool_result','tool_use_id':block['id'],
            'content':json.dumps(result,ensure_ascii=False,allow_nan=False),
            'is_error':result['status']=='error'}
