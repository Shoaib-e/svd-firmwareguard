#include "stm32h5xx.h"
void SPI1_Init(void) {
    RCC->APB2ENR |= RCC_APB2ENR_SPI1EN;
    SPI1->CFG1 = (7U << SPI_CFG1_DSIZE_Pos);          /* 8-bit */
    SPI1->CFG2 = SPI_CFG2_MASTER | SPI_CFG2_SSM;      /* mode 0 = CPOL/CPHA 0 */
    SPI1->CR1 |= SPI_CR1_SSI;
    SPI1->CR1 |= SPI_CR1_SPE;
}
uint8_t SPI1_Transfer(uint8_t tx) {
    SPI1->CR1 |= SPI_CR1_CSTART;
    while (!(SPI1->SR & SPI_SR_TXP)) {}
    *(volatile uint8_t *)&SPI1->TXDR = tx;
    while (!(SPI1->SR & SPI_SR_RXP)) {}
    return *(volatile uint8_t *)&SPI1->RXDR;
}
