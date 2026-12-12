import { describe, expect, it } from 'vitest'
import { findCreditShopPreset, matchCreditShopPreset, planPowerStations } from './creditShop'

describe('credit shop threshold presets', () => {
  it('names the saved threshold by base layout and treats other numbers as custom', () => {
    expect(matchCreditShopPreset(0.045)).toMatchObject({ label: '二电', power: '2', clue: false })
    expect(matchCreditShopPreset('0.036')).toMatchObject({ label: '三电', power: '3' })
    expect(matchCreditShopPreset(0.043)).toMatchObject({ label: '二电带线索号', clue: true })
    expect(matchCreditShopPreset(0.032)).toMatchObject({ label: '三电带线索号', clue: true })
    for (const value of [0.05, 0, null, '', undefined, Number.NaN])
      expect(matchCreditShopPreset(value)).toBeNull()
  })

  it('finds the reference value from the power stations and the clue account choice', () => {
    expect(findCreditShopPreset('3', false).value).toBe(0.036)
    expect(findCreditShopPreset('2', true).value).toBe(0.043)
    expect(findCreditShopPreset('custom', false)).toBeNull()
  })

  it('counts the power stations placed in the plan', () => {
    expect(
      planPowerStations({
        room_1_1: { name: '发电站' },
        room_2_1: { name: '发电站' },
        room_3_1: { name: '制造站' },
        central: { name: '发电站' }
      })
    ).toBe(2)
    expect(planPowerStations({})).toBe(0)
    expect(planPowerStations(null)).toBe(0)
  })
})
