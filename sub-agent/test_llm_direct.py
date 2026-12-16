#!/usr/bin/env python3
"""直接測試 LLM 連接"""
import os
import asyncio
from agent.llm_client import LLMClient

async def main():
    # 使用 DeepSeek
    os.environ['LLM_API_KEY'] = os.getenv('DEEPSEEK_API_KEY', '')
    os.environ['LLM_BASE_URL'] = 'https://api.deepseek.com'
    os.environ['LLM_MODEL'] = 'deepseek-chat'
    
    print(f"API Key: {os.environ['LLM_API_KEY'][:20]}...")
    print(f"Base URL: {os.environ['LLM_BASE_URL']}")
    print(f"Model: {os.environ['LLM_MODEL']}")
    print("\n測試 LLM 連接...")
    
    try:
        client = LLMClient()
        messages = [{"role": "user", "content": "你好，請用一句話介紹你自己"}]
        response = await client.chat(messages, max_tokens=100)
        
        print("\n✅ LLM 調用成功！")
        print(f"回應: {response.get('content', '')}")
        
        if response.get('error'):
            print(f"❌ 錯誤: {response['error']}")
            return 1
        
        return 0
    except Exception as e:
        print(f"\n❌ LLM 調用失敗: {e}")
        import traceback
        traceback.print_exc()
        return 1

if __name__ == "__main__":
    exit(asyncio.run(main()))
