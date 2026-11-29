import { useEffect, useState } from 'react';

export default function App() {
  const [health, setHealth] = useState(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let cancelled = false;
    fetch('/api/health')
      .then((res) => {
        if (!res.ok) {
          throw new Error(`HTTP ${res.status}`);
        }
        return res.json();
      })
      .then((data) => {
        if (!cancelled) {
          setHealth(data);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setError(err.message || '请求失败');
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return (
    <main style={{ fontFamily: 'system-ui, sans-serif', padding: '2rem', maxWidth: 800, margin: '0 auto' }}>
      <h1>迷你智算平台（Mini AI Computing Platform）</h1>
      <p>第 1 阶段连通性验证（通过相对路径 <code>/api/health</code> 访问后端）：</p>
      {error && <p style={{ color: '#b91c1c' }}>连接失败：{error}</p>}
      {!error && !health && <p>正在检查服务状态...</p>}
      {health && (
        <pre style={{ background: '#f3f4f6', padding: '1rem', borderRadius: 8 }}>
          {JSON.stringify(health, null, 2)}
        </pre>
      )}
    </main>
  );
}
