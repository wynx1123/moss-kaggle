"""Schema driven primitive workflow inputs without placeholder editing."""
from __future__ import annotations

import copy
import math
import re

import httpx
from fastapi import Request
from workflow_support import WorkflowError, workflow_hash


def validate_loras(value):
    if not isinstance(value, list) or len(value) > 64:
        raise WorkflowError('LoRA 应为最多 64 个独立覆盖项')
    result = copy.deepcopy(value)
    for item in result:
        if not isinstance(item, dict) or set(item) - {'node_id', 'lora_name', 'strength_model', 'strength_clip', 'enabled'}:
            raise WorkflowError('LoRA 覆盖项无效')
        name = item.get('lora_name', '')
        if not isinstance(name, str) or len(name) > 260 or '\x00' in name:
            raise WorkflowError('LoRA 文件名无效')
        name = name.strip().replace('\\', '/')
        if name.startswith('/') or re.match(r'^[A-Za-z]:', name) or '..' in name.split('/'):
            raise WorkflowError('LoRA 必须为受控相对文件名')
        item['lora_name'] = name
        if 'node_id' in item and (not isinstance(item['node_id'], str) or not re.fullmatch(r'[0-9A-Za-z_.-]{1,80}', item['node_id'])):
            raise WorkflowError('LoRA 节点无效')
        if 'enabled' in item and type(item['enabled']) is not bool:
            raise WorkflowError('LoRA 开关必须为布尔值')
        for key in ('strength_model', 'strength_clip'):
            if key in item and (type(item[key]) not in (int, float) or not math.isfinite(item[key]) or not -4 <= item[key] <= 4):
                raise WorkflowError('LoRA 强度须为 -4 到 4')
    return result


def describe_form(bundle, info, *, name='', locked=None, hidden=None):
    graph = bundle['workflow']
    groups, values = [], {}
    locked, hidden = set(locked or []), set(hidden or [])
    for nid, node in graph.items():
        definition = info.get(node['class_type'], {}).get('input', {})
        definitions = {**definition.get('required', {}), **definition.get('optional', {})}
        fields = []
        for key, value in node['inputs'].items():
            spec = definitions.get(key)
            if (isinstance(value, str) and re.search(r'%[^%]+%', value)) or isinstance(value, list) or not isinstance(spec, list) or not spec:
                continue
            data_type = spec[0]
            options = spec[1] if len(spec) > 1 and isinstance(spec[1], dict) else {}
            if data_type == 'COMBO' and isinstance(options.get('options'), list):
                data_type = options['options']
            field_type = ('select' if isinstance(data_type, list) else
                          'number' if data_type in ('INT','FLOAT') else
                          'boolean' if data_type == 'BOOLEAN' else
                          'text' if data_type == 'STRING' else None)
            if field_type is None or type(value) not in (str,int,float,bool):
                continue
            identity = nid+'.'+key
            field = {'id':identity, 'node_id':nid, 'input':key, 'label':key, 'type':field_type,
                     'value':value, 'advanced': bool(options.get('advanced', key not in ('text','prompt','seed','noise_seed','steps','cfg','width','height','image'))),
                     'locked':identity in locked, 'hidden':identity in hidden}
            if field_type == 'select':
                field['options'] = data_type
            for parameter in ('min','max','step','multiline'):
                if parameter in options:
                    field[parameter] = options[parameter]
            fields.append(field)
            values[identity] = value
        if fields:
            groups.append({'node_id':nid, 'title':node.get('_meta',{}).get('title',node['class_type']),
                           'class_type':node['class_type'], 'fields':fields})
    return {'wf':name, 'workflow_hash':workflow_hash(graph), 'groups':groups, 'values':values}


def apply_workflow_values(bundle, info, values, *, locked=None):
    if not isinstance(values, dict) or len(values) > 2000:
        raise WorkflowError('节点表单值须为最多 2000 项的字典')
    form = describe_form(bundle, info)
    fields = {field['id']:field for group in form['groups'] for field in group['fields']}
    result = copy.deepcopy(bundle)
    for identity, value in values.items():
        if identity not in fields or identity in (locked or []):
            raise WorkflowError('节点输入不存在、为连线或已锁定')
        field = fields[identity]
        node = result['workflow'][field['node_id']]
        specification = {**info[node['class_type']]['input'].get('required',{}), **info[node['class_type']]['input'].get('optional',{})}[field['input']]
        if field['type'] == 'number':
            if type(value) not in (int,float) or not math.isfinite(value) or (specification[0]=='INT' and type(value) is not int):
                raise WorkflowError('节点数值类型无效')
            if ('min' in field and value < field['min']) or ('max' in field and value > field['max']):
                raise WorkflowError('节点数值超出运行时范围')
        elif field['type'] == 'boolean' and type(value) is not bool:
            raise WorkflowError('节点布尔值类型无效')
        elif field['type'] == 'select' and value not in field['options']:
            raise WorkflowError('节点选项不在运行时枚举中')
        elif field['type'] == 'text' and (not isinstance(value,str) or len(value)>40000 or '\x00' in value):
            raise WorkflowError('节点文本格式或长度无效')
        node['inputs'][field['input']] = value
    return result


def attach_forms(gateway):
    async def info():
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.get(gateway.COMFY+'/object_info')
            response.raise_for_status()
            return response.json()

    @gateway.app.get('/workflow/form')
    async def get_form(request: Request):
        gateway.check_auth(request)
        name = request.query_params.get('name', '')
        return describe_form(gateway.saved_bundle(name), await info(), name=name)

    @gateway.app.post('/workflow/form')
    async def change_form(request: Request):
        gateway.check_auth(request)
        body = await gateway.workflow_body(request)
        name = body.get('wf', '')
        definitions = await info()
        supplied = body.get('workflow_bundle')
        source = gateway.normalize_workflow(supplied) if supplied is not None else gateway.saved_bundle(name)
        bundle = apply_workflow_values(source, definitions, body.get('values',{}), locked=body.get('locked', []))
        for key in ('locked','hidden'):
            if not isinstance(body.get(key,[]),list) or any(not isinstance(value,str) for value in body.get(key,[])):
                raise WorkflowError('节点锁定或隐藏列表格式无效')
        return {'ok':True, 'bundle':bundle, 'form':describe_form(bundle,definitions,name=name,locked=body.get('locked'),hidden=body.get('hidden'))}
