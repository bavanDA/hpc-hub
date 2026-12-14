// Add a server: what a server is (kind "server"), when it has no Slurm, the machine line on its card, and an address
// pasted whole ("jdoe@lab.example.edu:2222").
import { describe, expect, it } from 'vitest'

import type { Cluster, Machine, Session } from '../../types/clusters'
import { gpuNames, isServer, machineLine, noSlurm, parseAddress } from './server'

const SERVER = { kind: 'server', slurm: false } as Pick<Cluster, 'kind' | 'slurm'>
const MACHINE: Machine = { os: 'Ubuntu 24.04', cores: 32, mem_gb: 125, gpus: ['NVIDIA A100', 'NVIDIA A100'], hostname: 'n0042' }

describe('isServer and noSlurm', () => {
  it('a cluster, or an older backend without kind, is no server and always has Slurm', () => {
    expect(isServer({ kind: 'cluster' })).toBe(false)
    expect(isServer({})).toBe(false)
    expect(isServer(null)).toBe(false)
    expect(noSlurm({})).toBe(false)
    expect(noSlurm({ kind: 'cluster', slurm: false })).toBe(false)
  })
  it('a server has no Slurm unless Check found it', () => {
    expect(isServer(SERVER)).toBe(true)
    expect(noSlurm(SERVER)).toBe(true)
    expect(noSlurm({ kind: 'server' })).toBe(true)
    expect(noSlurm({ kind: 'server', slurm: true })).toBe(false)
  })
  it('while connected, what the sign-in found counts over what Check found', () => {
    const on = (slurm?: boolean): Pick<Session, 'connected' | 'slurm'> => ({ connected: true, slurm })
    expect(noSlurm(SERVER, on(true))).toBe(false)
    expect(noSlurm({ kind: 'server', slurm: true }, on(false))).toBe(true)
    expect(noSlurm(SERVER, on(undefined))).toBe(true)  // an older backend: Check's answer
    expect(noSlurm({ kind: 'server', slurm: true }, { connected: false, slurm: false })).toBe(false)
  })
})

describe('the machine line', () => {
  it('cores and memory, the GPUs by name, and no Slurm', () => {
    expect(machineLine(MACHINE, false)).toBe('32 cores, 125 GB · 2 × A100 · no Slurm')
    expect(machineLine(MACHINE, true, true)).toBe('Ubuntu 24.04 · 32 cores, 125 GB · 2 × A100 · Slurm')
  })
  it('never a bare GPU count', () => {
    expect(gpuNames(['A100', 'L40', 'A100'])).toBe('2 × A100, L40')
    expect(gpuNames(['NVIDIA H100 80GB HBM3'])).toBe('H100')
    // as the backend sends them (maker dropped) and as nvidia-smi names them
    expect(gpuNames(['A100-SXM4-80GB', 'A100-SXM4-80GB'])).toBe('2 × A100')
    expect(gpuNames(['NVIDIA A100-PCIE-40GB', 'Tesla V100-SXM2-32GB', 'NVIDIA GeForce RTX 3090', 'NVIDIA L40S',
      'NVIDIA H100 NVL', 'NVIDIA RTX A6000'])).toBe('A100, V100, RTX 3090, L40S, H100, RTX A6000')
    expect(machineLine(MACHINE, false)).not.toMatch(/\d GPUs?\b/)
  })
  it('without GPUs or a machine read yet', () => {
    expect(machineLine({ ...MACHINE, gpus: [] }, false)).toBe('32 cores, 125 GB · no Slurm')
    expect(machineLine(null, false)).toBe('no Slurm')
  })
})

describe('an address pasted whole', () => {
  it('user@host:port fills the user name and port', () => {
    expect(parseAddress('jdoe@lab.example.edu:2222')).toEqual({ host: 'lab.example.edu', user: 'jdoe', port: 2222 })
    expect(parseAddress(' jdoe@host:2222 ')).toEqual({ host: 'host', user: 'jdoe', port: 2222 })
  })
  it('an ssh command too', () => {
    expect(parseAddress('ssh -p 2222 jdoe@lab.example.edu')).toEqual({ host: 'lab.example.edu', user: 'jdoe', port: 2222 })
    expect(parseAddress('ssh jdoe@lab.example.edu')).toEqual({ host: 'lab.example.edu', user: 'jdoe' })
  })
  it('a plain host, or something else, stays as it is', () => {
    expect(parseAddress('lab.example.edu')).toEqual({ host: 'lab.example.edu' })
    expect(parseAddress('lab.example.edu:99999')).toEqual({ host: 'lab.example.edu' })
    expect(parseAddress('two words')).toEqual({ host: 'two words' })
  })
})
