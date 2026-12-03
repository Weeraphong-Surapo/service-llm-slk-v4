"""Bounded declarative output notation, never executed as code."""
import json
import math
import re


def object_shape(props):
    return dict(type='object',properties=props,required=list(props),additionalProperties=False)


def requested_shape(prompt):
    m=re.search(r'(?:โครงสร้าง\s*JSON\s*ที่ต้องการ|requested\s+JSON\s+structure)\s*:\s*(?=\{)',prompt,re.I)
    if not m:return None
    text=prompt[m.end():].strip();lex=re.compile(r'\s*("(?:[^"\\]|\\.)*"|[a-z]+|[\[\]{},:|])');tokens=[];i=0
    while i<len(text):
        tok=lex.match(text,i)
        if not tok or len(tokens)>900:raise ValueError('invalid_schema_token')
        tokens.append(tok[1]);i=tok.end()
    i=0
    def take(expected=None):
        nonlocal i
        if i>=len(tokens) or expected and tokens[i]!=expected:raise ValueError('invalid_schema')
        t=tokens[i];i+=1;return t
    def at(t):return i<len(tokens) and tokens[i]==t
    def parse(depth=0):
        if depth>8:raise ValueError('schema_depth')
        t=take()
        if t=='{':
            props={}
            while not at('}'):
                key=take()
                if not key.startswith('"'):raise ValueError('invalid_key')
                key=json.loads(key)
                if not key or len(key)>80 or key in props or len(props)>=64:raise ValueError('invalid_key')
                take(':');props[key]=parse(depth+1)
                if not at(','):break
                take(',')
            take('}');return object_shape(props)
        if t=='[':
            sub=parse(depth+1);take(']');return dict(type='array',items=sub)
        if t not in ('boolean','string','number','integer'):raise ValueError('invalid_type')
        result={'type':t}
        if at('['):take('[');take(']');return dict(type='array',items=result)
        if at('|'):take('|');take('null');result={'anyOf':[result,{'type':'null'}]}
        return result
    s=parse()
    if i!=len(tokens):raise ValueError('invalid_schema_suffix')
    return prompt[:m.start()].strip(),s


def checked(schema,v):
    if 'anyOf' in schema:
        if v is None:return None
        return checked(schema['anyOf'][0],v)
    t=schema['type']
    if t=='object' and isinstance(v,dict) and v.keys()==schema['properties'].keys():
        for k,sub in schema['properties'].items():checked(sub,v[k])
    elif t=='array' and isinstance(v,list):
        for x in v:checked(schema['items'],x)
    elif not (t=='string' and isinstance(v,str) or t=='number' and type(v) in (float,int) and math.isfinite(v) or t=='integer' and type(v) is int or t=='boolean' and type(v) is bool):raise ValueError('output_schema_mismatch')
    return v
