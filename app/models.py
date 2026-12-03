from datetime import date, datetime

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


class Obra(Base):
    __tablename__ = "obras"
    id: Mapped[int] = mapped_column(primary_key=True)
    sigla: Mapped[str] = mapped_column(String(10), index=True)           # código Plannix, ex.: 8246
    etapa: Mapped[str] = mapped_column(String(80), default="")            # etapa do Plannix: cada etapa é uma obra no app
    nome_plannix: Mapped[str] = mapped_column(String(200))
    nome: Mapped[str] = mapped_column(String(80))                         # nome curto, editável
    prioridade: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ativa: Mapped[bool] = mapped_column(Boolean, default=True)
    pecas: Mapped[list["Peca"]] = relationship(back_populates="obra")
    plantas: Mapped[list["Planta"]] = relationship(back_populates="obra", order_by="Planta.ordem")


class Peca(Base):
    __tablename__ = "pecas"
    id: Mapped[int] = mapped_column(primary_key=True)
    obra_id: Mapped[int] = mapped_column(ForeignKey("obras.id"), index=True)
    codigo: Mapped[str] = mapped_column(String(30), unique=True)          # código Plannix (único por peça física)
    peca: Mapped[str] = mapped_column(String(60), index=True)             # nome no projeto, ex.: VR13
    produto: Mapped[str] = mapped_column(String(40))
    secao: Mapped[str] = mapped_column(String(40), default="")
    comprimento: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    item: Mapped[str] = mapped_column(String(20), default="")                # "Item" do Plannix: linha do contrato
    etapa: Mapped[str] = mapped_column(String(80), default="")               # "Etapa" do Plannix (estrutura/bloco), quando vem
    vol_projeto: Mapped[float | None] = mapped_column(Float, nullable=True)  # volume teórico de projeto (m³)
    fabricada: Mapped[bool] = mapped_column(Boolean, default=False)
    data_fabricacao: Mapped[date | None] = mapped_column(Date, nullable=True)
    origem_fabricacao: Mapped[str | None] = mapped_column(String(20), nullable=True)  # 'plannix' (com data) ou 'saiu_lista'
    data_baixa: Mapped[date | None] = mapped_column(Date, nullable=True)                # dia em que saiu da lista "a realizar"
    hora_armacao: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    hora_corte_dobra: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    forma_fab: Mapped[str] = mapped_column(String(60), default="")             # fôrma em que foi concretada (Plannix)
    traco: Mapped[str] = mapped_column(String(40), default="")                 # traço real do concreto (Plannix)
    taxa_aco_prot: Mapped[float | None] = mapped_column(Float, nullable=True)  # kg/m³ (Plannix)
    modelo_protensao: Mapped[str] = mapped_column(String(60), default="")
    peso_aco_frouxo: Mapped[float | None] = mapped_column(Float, nullable=True)  # kg por peça (Plannix)
    # expedição e montagem (Plannix, montagem.sql)
    data_carga: Mapped[date | None] = mapped_column(Date, nullable=True)        # carga programada
    num_carga: Mapped[str | None] = mapped_column(String(20), nullable=True)
    data_expedida: Mapped[date | None] = mapped_column(Date, nullable=True)
    data_descarga: Mapped[date | None] = mapped_column(Date, nullable=True)     # chegou na obra
    data_montada: Mapped[date | None] = mapped_column(Date, nullable=True)
    montada: Mapped[bool] = mapped_column(Boolean, default=False)
    data_plano_montagem: Mapped[date | None] = mapped_column(Date, nullable=True)
    ordem_montagem: Mapped[int | None] = mapped_column(Integer, nullable=True)
    atualizada_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    obra: Mapped[Obra] = relationship(back_populates="pecas")


class Importacao(Base):
    __tablename__ = "importacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    arquivo: Mapped[str] = mapped_column(String(200))
    tipo: Mapped[str] = mapped_column(String(20))                          # 'completa', 'a_realizar', 'programacao'
    criada_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    resumo: Mapped[dict] = mapped_column(JSON, default=dict)


class RevisaoProg(Base):
    """Uma versão da programação (planilha importada). Os itens ficam congelados para o programado x realizado."""
    __tablename__ = "revisoes_prog"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(200))
    criada_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    inicio: Mapped[date | None] = mapped_column(Date, nullable=True)
    fim: Mapped[date | None] = mapped_column(Date, nullable=True)
    rascunho: Mapped[bool] = mapped_column(Boolean, default=False)          # replanejamento ainda não publicado
    relatorio: Mapped[dict | None] = mapped_column(JSON, nullable=True)     # resumo do replanejamento automático
    itens: Mapped[list["ItemProg"]] = relationship(back_populates="revisao", cascade="all, delete-orphan")


class ItemProg(Base):
    __tablename__ = "itens_prog"
    id: Mapped[int] = mapped_column(primary_key=True)
    revisao_id: Mapped[int] = mapped_column(ForeignKey("revisoes_prog.id", ondelete="CASCADE"), index=True)
    data: Mapped[date] = mapped_column(Date, index=True)
    nave: Mapped[str] = mapped_column(String(4), default="")
    forma: Mapped[str] = mapped_column(String(80), default="")
    obra: Mapped[str] = mapped_column(String(80), default="")
    peca: Mapped[str] = mapped_column(String(60), default="")
    codigo: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    produto: Mapped[str] = mapped_column(String(40), default="")
    secao: Mapped[str] = mapped_column(String(40), default="")
    comprimento: Mapped[float | None] = mapped_column(Float, nullable=True)
    qtd: Mapped[int] = mapped_column(Integer, default=1)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    tipo: Mapped[str] = mapped_column(String(30), default="")
    obs: Mapped[str] = mapped_column(String(300), default="")
    revisao: Mapped[RevisaoProg] = relationship(back_populates="itens")
    apontamento: Mapped["Apontamento | None"] = relationship(back_populates="item", uselist=False, cascade="all, delete-orphan")


class Apontamento(Base):
    """Apontamento do PCP sobre um item programado: realizado (S/N) e, quando não cumprido, causa e ação."""
    __tablename__ = "apontamentos"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("itens_prog.id", ondelete="CASCADE"), unique=True)
    realizado: Mapped[str | None] = mapped_column(String(1), nullable=True)   # 'S', 'N' ou vazio
    ocorrido: Mapped[str] = mapped_column(String(300), default="")   # o que houve (legado)
    data_execucao: Mapped[date | None] = mapped_column(Date, nullable=True)   # concretagem informada pelo PCP quando o Plannix não tem
    comentario: Mapped[str] = mapped_column(String(500), default="")
    causa: Mapped[str] = mapped_column(String(60), default="")
    acao: Mapped[str] = mapped_column(String(300), default="")
    responsavel: Mapped[str] = mapped_column(String(80), default="")
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    item: Mapped[ItemProg] = relationship(back_populates="apontamento")


class Programacao(Base):  # legado (versão 1); substituída por RevisaoProg/ItemProg
    __tablename__ = "programacao"
    __table_args__ = (UniqueConstraint("codigo", name="uq_prog_codigo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str] = mapped_column(String(30), index=True)
    data: Mapped[date | None] = mapped_column(Date, nullable=True)
    forma: Mapped[str] = mapped_column(String(60), default="")
    revisao: Mapped[str] = mapped_column(String(80), default="")


class Planta(Base):
    __tablename__ = "plantas"
    id: Mapped[int] = mapped_column(primary_key=True)
    obra_id: Mapped[int] = mapped_column(ForeignKey("obras.id"), index=True)
    titulo: Mapped[str] = mapped_column(String(120))                      # ex.: Pavimento 02
    ordem: Mapped[int] = mapped_column(Integer, default=0)
    arquivo: Mapped[str] = mapped_column(String(200))                     # caminho relativo em DATA_DIR
    largura: Mapped[float] = mapped_column(Float, default=0)
    altura: Mapped[float] = mapped_column(Float, default=0)
    rotacao: Mapped[int] = mapped_column(Integer, default=0)
    marcas: Mapped[list] = mapped_column(JSON, default=list)              # [{"peca": "VR13", "r": [x0,y0,x1,y1]}, ...]
    ligacoes: Mapped[dict | None] = mapped_column(JSON, nullable=True)    # ajustes manuais de "quem apoia em quem" (montagem)
    eixos: Mapped[list | None] = mapped_column(JSON, nullable=True)       # [[número, x], ...] lidos dos balões da planta
    area: Mapped[dict | None] = mapped_column(JSON, nullable=True)        # {"de": 1, "ate": 25, "x0": .., "x1": ..}: só isso é nosso
    tipos_fora: Mapped[list | None] = mapped_column(JSON, nullable=True)  # tipos "item|produto|seção" de outra estrutura com o mesmo nome
    criada_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    obra: Mapped[Obra] = relationship(back_populates="plantas")


class Forma(Base):
    """Fôrma (ou pista) de uma nave. Cada linha é uma versão com vigência: ampliar ou mudar a fôrma a partir de
    uma data encerra a versão anterior na véspera e cria outra com o mesmo código."""
    __tablename__ = "formas"
    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str] = mapped_column(String(30), index=True)          # ex.: N1F2 (igual entre versões)
    nave: Mapped[str] = mapped_column(String(4))                          # N1, N2, N3
    nome: Mapped[str] = mapped_column(String(60))                         # ex.: F2 80x60
    tipo: Mapped[str] = mapped_column(String(10), default="linear")       # linear | unidade | pista
    secao: Mapped[str] = mapped_column(String(40), default="")            # como a fábrica chama, ex.: 80x60
    secoes_aceitas: Mapped[str] = mapped_column(String(120), default="")  # adaptações, ex.: 40x60, 40x50
    produtos: Mapped[str] = mapped_column(String(120), default="")        # restringe por produto, ex.: ESCADA
    comprimento: Mapped[float | None] = mapped_column(Float, nullable=True)   # m úteis (linear e pista)
    capacidade: Mapped[float] = mapped_column(Float, default=1)           # linear/pista: giros por dia; unidade: peças por dia
    ritmo_dias: Mapped[int] = mapped_column(Integer, default=1)           # produz a cada N dias (escada 2 = 2)
    inicio: Mapped[date | None] = mapped_column(Date, nullable=True)      # vigência
    fim: Mapped[date | None] = mapped_column(Date, nullable=True)
    situacao: Mapped[str] = mapped_column(String(12), default="ativa")    # ativa | manutencao | desativada
    obs: Mapped[str] = mapped_column(String(300), default="")
    x: Mapped[float] = mapped_column(Float, default=0)                    # posição no desenho da nave (m)
    y: Mapped[float] = mapped_column(Float, default=0)

    def vigente(self, d: date) -> bool:
        return (self.inicio is None or self.inicio <= d) and (self.fim is None or self.fim >= d) and self.situacao != "desativada"

    @property
    def nome_completo(self) -> str:
        extra = f" ({self.comprimento:g}m)" if self.comprimento else ""
        return f"{self.nave} - {self.nome}{extra}"


class Armacao(Base):
    """Armação marcada no app. Vale para a peça (código), não para a linha da programação: se a peça muda de dia
    ou de revisão, continua armada. Lotes sem código (ex.: NJ da planilha) ficam pelo item."""
    __tablename__ = "armacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    codigo: Mapped[str | None] = mapped_column(String(30), nullable=True, unique=True)
    item_id: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True)
    armado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    obs: Mapped[str] = mapped_column(String(200), default="")


class Divulgacao(Base):
    """Lista de armação divulgada ao armador para um dia (foto da programação no momento da divulgação)."""
    __tablename__ = "divulgacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    dia: Mapped[date] = mapped_column(Date, index=True)
    revisao_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    itens: Mapped[list] = mapped_column(JSON, default=list)   # [{id, codigo, obra, peca, forma, nave, secao, comp, qtd, produto}]


class Perfil(Base):
    """Perfil de acesso: nível por módulo (nenhum, ver, editar)."""
    __tablename__ = "perfis"
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(60), unique=True)
    permissoes: Mapped[dict] = mapped_column(JSON, default=dict)
    sistema: Mapped[bool] = mapped_column(Boolean, default=False)   # Administrador: tudo, não editável
    usuarios: Mapped[list["Usuario"]] = relationship(back_populates="perfil")


class Usuario(Base):
    __tablename__ = "usuarios"
    id: Mapped[int] = mapped_column(primary_key=True)
    login: Mapped[str] = mapped_column(String(60), unique=True)
    nome: Mapped[str] = mapped_column(String(120), default="")
    senha_hash: Mapped[str] = mapped_column(String(200))
    perfil_id: Mapped[int] = mapped_column(ForeignKey("perfis.id"))
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    trocar_senha: Mapped[bool] = mapped_column(Boolean, default=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    ultimo_acesso: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    perfil: Mapped[Perfil] = relationship(back_populates="usuarios")


class Auditoria(Base):
    """Quem alterou o quê (toda gravação feita no app)."""
    __tablename__ = "auditoria"
    id: Mapped[int] = mapped_column(primary_key=True)
    quando: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    login: Mapped[str] = mapped_column(String(60), default="")
    acao: Mapped[str] = mapped_column(String(300), default="")


class CadastroPeca(Base):
    """Características do tipo de peça (obra + nome), lidas da prancha de detalhamento. Todas as unidades do
    Plannix com esse nome na obra herdam este cadastro."""
    __tablename__ = "cadastro_pecas"
    __table_args__ = (UniqueConstraint("obra_id", "peca", "etapas"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    obra_id: Mapped[int] = mapped_column(ForeignKey("obras.id"), index=True)
    peca: Mapped[str] = mapped_column(String(40))
    etapas: Mapped[str] = mapped_column(String(120), default="")     # itens (etapas/blocos) do Plannix a que a prancha se aplica
    prancha: Mapped[str] = mapped_column(String(20), default="")
    revisao: Mapped[str] = mapped_column(String(10), default="")
    arquivo: Mapped[str] = mapped_column(String(300), default="")      # caminho relativo do PDF
    nome_arquivo: Mapped[str] = mapped_column(String(200), default="")
    fonte: Mapped[str] = mapped_column(String(10), default="texto")    # texto | ocr
    quantidade: Mapped[float | None] = mapped_column(Float, nullable=True)
    volume_un: Mapped[float | None] = mapped_column(Float, nullable=True)
    peso: Mapped[float | None] = mapped_column(Float, nullable=True)
    area: Mapped[float | None] = mapped_column(Float, nullable=True)
    fck: Mapped[float | None] = mapped_column(Float, nullable=True)
    fcj: Mapped[float | None] = mapped_column(Float, nullable=True)
    cobrimento: Mapped[float | None] = mapped_column(Float, nullable=True)
    aco_passivo: Mapped[float | None] = mapped_column(Float, nullable=True)   # kg por peça
    aco_ativo: Mapped[float | None] = mapped_column(Float, nullable=True)     # kg por peça
    cordoalhas: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cord_diam: Mapped[str] = mapped_column(String(20), default="")
    forca: Mapped[float | None] = mapped_column(Float, nullable=True)         # kgf por cordoalha
    contraflecha: Mapped[float | None] = mapped_column(Float, nullable=True)
    icamento: Mapped[str] = mapped_column(String(120), default="")
    neoprene: Mapped[str] = mapped_column(String(120), default="")
    bitolas: Mapped[dict] = mapped_column(JSON, default=dict)                 # {"12.5": kg}
    itens: Mapped[list] = mapped_column(JSON, default=list)
    alertas: Mapped[list] = mapped_column(JSON, default=list)
    etapa2_indicios: Mapped[list] = mapped_column(JSON, default=list)       # o que a leitura achou na prancha
    etapa2: Mapped[str] = mapped_column(String(4), default="")               # decisão manual: "" (automático) | sim | nao
    etapa2_obs: Mapped[str] = mapped_column(String(120), default="")         # o que vai na 2ª etapa (ex.: consolo)
    situacao: Mapped[str] = mapped_column(String(12), default="ok")           # ok | revisar | conferido
    historico: Mapped[list] = mapped_column(JSON, default=list)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    obra: Mapped["Obra"] = relationship()

    @property
    def segunda_etapa(self) -> bool:
        if self.etapa2 in ("sim", "nao"):
            return self.etapa2 == "sim"
        return bool(self.etapa2_indicios)

    @property
    def protensao(self) -> str:
        return f"{self.cordoalhas}×Ø{self.cord_diam}" if self.cordoalhas else ""


class Config(Base):
    """Valores soltos do sistema (ex.: hash do token da sincronização do Plannix, último contato)."""
    __tablename__ = "config"
    chave: Mapped[str] = mapped_column(String(60), primary_key=True)
    valor: Mapped[str] = mapped_column(Text, default="")      # era VARCHAR(500): resumo do aço e e-mail passam disso


class DesenhoAutodoc(Base):
    """Arquivo listado no Autodoc (relatório 'Exportar' de um diretório), ligado à peça pelo título."""
    __tablename__ = "desenhos_autodoc"
    __table_args__ = (UniqueConstraint("projeto", "codigo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    projeto: Mapped[str] = mapped_column(String(120))                    # ex.: 8249-BAY-GALPÃO USIBA
    obra_id: Mapped[int | None] = mapped_column(ForeignKey("obras.id"), nullable=True)
    codigo: Mapped[str] = mapped_column(String(160))                     # nome do arquivo no Autodoc
    extensao: Mapped[str] = mapped_column(String(10), default="")
    revisao: Mapped[str] = mapped_column(String(10), default="")
    titulo: Mapped[str] = mapped_column(String(200), default="")
    pecas: Mapped[list] = mapped_column(JSON, default=list)              # nomes de peça tirados do título
    status: Mapped[str] = mapped_column(String(30), default="")
    data: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    obsoleto: Mapped[bool] = mapped_column(Boolean, default=False)
    pasta: Mapped[str] = mapped_column(String(300), default="")
    link: Mapped[str] = mapped_column(String(300), default="")
    observacoes: Mapped[str] = mapped_column(String(500), default="")
    url: Mapped[str] = mapped_column(String(500), default="")             # link do arquivo (só o robô preenche)
    hash: Mapped[str] = mapped_column(String(64), default="")              # muda quando o arquivo muda
    hash_baixado: Mapped[str] = mapped_column(String(64), default="")      # versão já enviada ao leitor de pranchas
    arquivo: Mapped[str] = mapped_column(String(300), default="")         # PDF baixado pelo PC (caminho em DATA_DIR)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    @property
    def bloqueado(self) -> bool:
        return (self.status or "").strip().lower() != "aprovado"


class Premissa(Base):
    """Premissa do replanejamento automático, editável na tela. Tipos:
    excluir (não programar), somente (da obra, só o que casar), nao_antes (só a partir de 'de'), primeiro (fura a fila),
    parar_forma (fôrma sem produção de 'de' a 'ate'), avulsa (peça fora do Plannix com data e fôrma fixas),
    pendente (Plannix diz fabricada em 'de', mas não foi), max_por_dia (no máximo 'limite' peças por fôrma por dia)."""
    __tablename__ = "premissas"
    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(20))
    obra: Mapped[str] = mapped_column(String(80), default="")
    pecas: Mapped[str] = mapped_column(String(300), default="")      # nomes separados por vírgula
    produto: Mapped[str] = mapped_column(String(40), default="")
    secoes: Mapped[str] = mapped_column(String(120), default="")     # separadas por vírgula
    forma: Mapped[str] = mapped_column(String(30), default="")       # código da fôrma (ex.: N3ESC2)
    de: Mapped[date | None] = mapped_column(Date, nullable=True)
    ate: Mapped[date | None] = mapped_column(Date, nullable=True)
    volume: Mapped[float | None] = mapped_column(Float, nullable=True)
    limite: Mapped[int | None] = mapped_column(Integer, nullable=True)   # máximo por fôrma por dia
    obs: Mapped[str] = mapped_column(String(300), default="")
    ativa: Mapped[bool] = mapped_column(Boolean, default=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class ComplementoPeca(Base):
    """Informações adicionais do cadastro de produtos do Plannix (embutidos, consolos, neoprene...), por unidade."""
    __tablename__ = "complementos_peca"
    codigo: Mapped[str] = mapped_column(String(30), primary_key=True)
    sigla: Mapped[str] = mapped_column(String(10), default="")
    peca: Mapped[str] = mapped_column(String(60), default="")
    itens: Mapped[dict] = mapped_column(JSON, default=dict)                   # {"LUVA 20mm": 4, ...} só os não zerados
    detalhes: Mapped[dict | None] = mapped_column(JSON, nullable=True)        # por item: tipo, unidade, detalhe, material, dimensões
    dados: Mapped[dict | None] = mapped_column(JSON, nullable=True)           # da peça: acabamento, concreto, fck de saque, observação
    origem: Mapped[str] = mapped_column(String(20), default="relatorio")      # banco (notebook) | relatorio (arquivo)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AcoPeca(Base):
    """Aço da peça por bitola, do cadastro de armação do Plannix (PJACOPECA + aço dos complementos), por unidade."""
    __tablename__ = "aco_peca"
    codigo: Mapped[str] = mapped_column(String(30), primary_key=True)
    sigla: Mapped[str] = mapped_column(String(10), default="")
    peca: Mapped[str] = mapped_column(String(60), default="")
    itens: Mapped[list] = mapped_column(JSON, default=list)   # [{origem, tipo, bitola, produto, prot, kg, compr, pos}]
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Rejeicao(Base):
    """Rejeição da qualidade (Plannix, qualidade.sql): um evento por linha; a tabela é trocada inteira a cada leitura."""
    __tablename__ = "rejeicoes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(30), index=True)
    obra_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    sigla: Mapped[str] = mapped_column(String(20), default="")
    peca: Mapped[str] = mapped_column(String(60), default="")
    origem: Mapped[str] = mapped_column(String(10), default="")      # FB, QD2, ITEM, RECUSA
    etapa: Mapped[str] = mapped_column(String(60), default="")
    data: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    liberada: Mapped[bool] = mapped_column(Boolean, default=False)   # liberada depois da recusa (retrabalho aprovado)
    data_liberada: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(60), default="")
    item: Mapped[str] = mapped_column(String(300), default="")
    obs: Mapped[str] = mapped_column(String(300), default="")


class Acessorio(Base):
    """Acessório (complemento) controlado em estoque. chave = família::nome::unidade, a mesma da programação de materiais."""
    __tablename__ = "acessorios"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chave: Mapped[str] = mapped_column(String(200), unique=True)
    nome: Mapped[str] = mapped_column(String(160))
    familia: Mapped[str] = mapped_column(String(60), default="")
    un: Mapped[str] = mapped_column(String(20), default="un")
    dim: Mapped[str] = mapped_column(String(80), default="")    # medidas do cadastro do Plannix (Dim A x B x C)
    mat: Mapped[str] = mapped_column(String(80), default="")    # material do cadastro
    minimo: Mapped[float | None] = mapped_column(Float, nullable=True)
    obs: Mapped[str] = mapped_column(String(300), default="")
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class MovAcessorio(Base):
    """Movimento de estoque de acessório: contagem (valor contado), entrada, baixa (retirada para produção) ou ajuste."""
    __tablename__ = "mov_acessorios"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    acessorio_id: Mapped[int] = mapped_column(ForeignKey("acessorios.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(10))
    qtd: Mapped[float] = mapped_column(Float)
    projeto: Mapped[float | None] = mapped_column(Float, nullable=True)   # na baixa por peça: o que o projeto pede
    quando: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    quem: Mapped[str] = mapped_column(String(60), default="")
    obra: Mapped[str] = mapped_column(String(120), default="")
    peca: Mapped[str] = mapped_column(String(60), default="")
    codigo: Mapped[str] = mapped_column(String(30), default="")
    nave: Mapped[str] = mapped_column(String(10), default="")
    obs: Mapped[str] = mapped_column(String(300), default="")
    lote: Mapped[str] = mapped_column(String(40), default="")    # baixas feitas juntas (uma peça) ficam no mesmo lote


class FichaFab(Base):
    """Ficha de fabricação (manual da peça para produção/montagem): o que o PCP e a fábrica preencheram."""
    __tablename__ = "fichas_fab"
    codigo: Mapped[str] = mapped_column(String(30), primary_key=True)
    dados: Mapped[dict] = mapped_column(JSON, default=dict)
    alteracoes: Mapped[list] = mapped_column(JSON, default=list)              # [{quando, quem, campo, de, para}]
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    atualizado_por: Mapped[str] = mapped_column(String(60), default="")


class QuadroItem(Base):
    """Quadro de atividades e anotações (PCP e gerência): notas, tarefas e traços de caneta num quadro grande."""
    __tablename__ = "quadro_itens"
    id: Mapped[int] = mapped_column(primary_key=True)
    quadro: Mapped[str] = mapped_column(String(40), default="geral")
    tipo: Mapped[str] = mapped_column(String(10), default="nota")          # nota | tarefa | traco
    texto: Mapped[str] = mapped_column(Text, default="")
    cor: Mapped[str] = mapped_column(String(20), default="amarelo")
    x: Mapped[float] = mapped_column(Float, default=0)
    y: Mapped[float] = mapped_column(Float, default=0)
    w: Mapped[float] = mapped_column(Float, default=220)
    h: Mapped[float] = mapped_column(Float, default=160)
    z: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="")           # tarefa: a_fazer | fazendo | feito
    responsavel: Mapped[str] = mapped_column(String(60), default="")
    prazo: Mapped[date | None] = mapped_column(Date, nullable=True)
    pontos: Mapped[dict | None] = mapped_column(JSON, nullable=True)       # traço: {"c": cor, "l": largura, "p": [[x, y], ...]}
    andamento: Mapped[int] = mapped_column(Integer, default=0)            # tarefa: 0 a 100 %
    historico: Mapped[list | None] = mapped_column(JSON, nullable=True)    # tarefa: [{"q": quando, "u": quem, "o": o que mudou}]
    criado_por: Mapped[str] = mapped_column(String(60), default="")
    criado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    atualizado_por: Mapped[str] = mapped_column(String(60), default="")
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class EtapaBip(Base):
    """Bip de uma etapa da fábrica no Plannix (etapas.sql): corte e dobra, armação, fôrma, fôrma+armação, concretagem,
    acabamento. A tabela é trocada inteira a cada leitura; verif = situação da verificação (L, R, P, A ou vazio)."""
    __tablename__ = "etapas_bip"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    codigo: Mapped[str] = mapped_column(String(30), index=True)
    etapa: Mapped[str] = mapped_column(String(20), index=True)
    quando: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    registro: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    equipe: Mapped[str] = mapped_column(String(20), default="")
    homens: Mapped[float | None] = mapped_column(Float, nullable=True)
    horas: Mapped[float | None] = mapped_column(Float, nullable=True)
    valor: Mapped[float | None] = mapped_column(Float, nullable=True)
    forma: Mapped[str] = mapped_column(String(30), default="")
    mobile: Mapped[bool] = mapped_column(Boolean, default=False)
    verif: Mapped[str] = mapped_column(String(1), default="")
    data_verif: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RDFDia(Base):
    """Relatório diário de fabricação de uma área (N1, N2, N3 ou ARM) num dia: ocorrências lançadas pela Produção ou
    pelo PCP e, quando o dia é fechado, o retrato do que foi calculado (não muda mais) e o envio por e-mail."""
    __tablename__ = "rdf_dias"
    __table_args__ = (UniqueConstraint("dia", "area"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    dia: Mapped[date] = mapped_column(Date, index=True)
    area: Mapped[str] = mapped_column(String(4))
    ocorrencias: Mapped[dict] = mapped_column(JSON, default=dict)
    fechado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fechado_por: Mapped[str] = mapped_column(String(60), default="")
    retrato: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    envio: Mapped[dict | None] = mapped_column(JSON, nullable=True)      # {"pedido": iso, "enviado": iso, "ok": bool, "erro": str}
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    atualizado_por: Mapped[str] = mapped_column(String(60), default="")
