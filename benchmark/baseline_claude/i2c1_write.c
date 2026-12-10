#include "stm32h5xx.h"
void I2C1_Init(void) {
    RCC->AHB2ENR  |= RCC_AHB2ENR_GPIOBEN;
    RCC->APB1LENR |= RCC_APB1LENR_I2C1EN;
    GPIOB->MODER = (GPIOB->MODER & ~((3U << 16) | (3U << 18))) | (2U << 16) | (2U << 18);
    GPIOB->OTYPER |= (1U << 8) | (1U << 9);
    GPIOB->AFR[1] |= (4U << 0) | (4U << 4);
    I2C1->TIMINGR = 0x00707CBB;                       /* ~100 kHz, example value */
    I2C1->CR1 |= I2C_CR1_PE;
}
void I2C1_WriteByte(uint8_t addr, uint8_t data) {
    I2C1->CR2 = (addr << 1) | (1U << 16) | I2C_CR2_AUTOEND | I2C_CR2_START;
    while (!(I2C1->ISR & I2C_ISR_TXIS)) {}
    I2C1->TXDR = data;
    while (!(I2C1->ISR & I2C_ISR_STOPF)) {}
    I2C1->ICR = I2C_ICR_STOPCF;
}
