import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import '../styles.css'
import Check from './Check'

createRoot(document.getElementById('root')!).render(<StrictMode><Check /></StrictMode>)
