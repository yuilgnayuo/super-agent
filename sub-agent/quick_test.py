#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用 Agent - 一键测试（Python版本）
解决Git Bash中文乱码问题
"""

import sys
import json
import requests
import time

def main():
    # 设置UTF-8输出
    if sys.platform == 'win32':
        import codecs
        sys.stdout = codecs.getwriter('utf-8')(sys.stdout.buffer, 'strict')
    
    print('=' * 60)
    print('  通用 Agent - 一键测试')
    print('=' * 60)
    print()
    
    # 获取用户输入
    user_input = sys.argv[1] if len(sys.argv) > 1 else "你能做什么"
    base_url = "http://localhost:8000"
    
    print(f'📝 用户输入: {user_input}')
    print()
    
    # 创建会话
    print('⏳ 创建会话中...')
    try:
        response = requests.post(
            f"{base_url}/api/v1/sessions",
            json={"user_input": user_input},
            headers={"Content-Type": "application/json; charset=utf-8"}
        )
        
        if response.status_code != 200:
            print(f'❌ 创建会话失败: {response.status_code}')
            print(f'   详情: {response.text}')
            return 1
        
        session_data = response.json()
        session_id = session_data["session_id"]
        print(f'✓ 会话已创建: {session_id}')
        print()
        
    except Exception as e:
        print(f'❌ 创建会话失败: {e}')
        return 1
    
    # 连接SSE流
    print('📡 连接 SSE 流...')
    print('-' * 60)
    
    try:
        stream_url = f"{base_url}/api/v1/sessions/{session_id}/stream"
        with requests.get(stream_url, stream=True) as r:
            status = None
            for line in r.iter_lines(decode_unicode=True):
                if line:
                    # 实时输出，强制刷新缓冲区
                    print(line, flush=True)
                    
                    # 检查是否完成
                    if line.startswith('data: '):
                        try:
                            data = json.loads(line[6:])
                            if data.get('method') == 'message_chunk' and data.get('is_final'):
                                status = data.get('data', {}).get('status', 'completed')
                        except:
                            pass
        
        print()
        print('=' * 60)
        if status == 'completed':
            print('✅ 测试完成')
            return 0
        else:
            print('⚠️  测试结束（状态未知）')
            return 0
            
    except Exception as e:
        print()
        print('=' * 60)
        print(f'❌ 测试失败: {e}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
