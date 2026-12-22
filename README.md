# Organizador de vagas

Aplicação local em Python para pesquisar vagas remotas em APIs públicas, filtrar resultados e acompanhar candidaturas em SQLite. O perfil incluído neste repositório é **fictício** e serve apenas para demonstração.

## Funcionalidades

- Consulta às fontes públicas Remotive e Himalayas.
- Filtros de elegibilidade e prevenção de vagas duplicadas.
- Painel local de acompanhamento.
- Geração de currículo PDF/DOCX a partir de um perfil JSON.
- Suíte com 33 testes automatizados.

## Testes

Requer Python 3.11 ou superior. Na raiz do projeto:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests
```

Os 33 testes passaram na cópia pública antes da publicação.

## Dados de demonstração

`profile.json` contém somente informações fictícias. Substitua os campos por seus próprios dados **em uma cópia local**. Evite publicar currículos, bancos de dados e arquivos de sessão.

## Limitações

A consulta de vagas não equivale a uma candidatura enviada. O projeto não contém adaptadores de envio automático habilitados por padrão. Qualquer integração com formulários externos exige configuração específica e confirmação de sucesso.

## Desenvolvimento

Projeto desenvolvido com assistência de IA. Os fluxos e testes foram revisados durante a preparação desta versão pública.
