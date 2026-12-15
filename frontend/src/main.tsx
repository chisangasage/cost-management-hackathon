import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import { signIn, startAuth } from './lib/auth'
import './tailwind.css'
import './styles.css'

const root = ReactDOM.createRoot(document.getElementById('root')!)

startAuth()
  .then(ready => { if (ready) root.render(<React.StrictMode><App /></React.StrictMode>) })
  .catch((error: Error) => root.render(<main className="content"><div className="notice error" role="alert">
    {error.message || 'Sign-in failed.'} <button className="text-button" onClick={signIn}>Sign in again</button>
  </div></main>))
