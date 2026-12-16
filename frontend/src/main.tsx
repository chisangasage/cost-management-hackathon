import React from 'react'
import ReactDOM from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { TooltipProvider } from '@/components/ui/tooltip'
import { Toaster } from '@/components/ui/toast'
import { queryClient } from '@/lib/data'
import AuthGate from './AuthGate'
import './tailwind.css'
import './styles.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode><QueryClientProvider client={queryClient}><TooltipProvider>
    <Toaster><AuthGate /></Toaster>
  </TooltipProvider></QueryClientProvider></React.StrictMode>,
)
