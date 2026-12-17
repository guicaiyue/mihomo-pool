"""StoreRepositories 门面：一次构造所有状态/审计 repository。"""
from .repos_audit import (DecisionsRepository, EventsRepository,
                          ExportStateRepository, ProbeSamplesRepository)
from .repos_state import (DelaysRepository, IpqRepository,
                          LocalIdentityRepository, NodeChainsRepository,
                          NodeOverridesRepository, PolicyStateRepository,
                          PortEntriesRepository, SecretsRepository,
                          SettingsRepository, SourceMetaRepository,
                          SourcesRepository)


class StoreRepositories:
    def __init__(self, store, port_range=None):
        self.store = store
        self.settings = SettingsRepository(store, port_range=port_range)
        self.secrets = SecretsRepository(store)
        self.local = LocalIdentityRepository(store)
        self.source_meta = SourceMetaRepository(store)
        self.port_entries = PortEntriesRepository(store)
        self.disabled = NodeOverridesRepository(store)
        self.chains = NodeChainsRepository(store)
        self.delays = DelaysRepository(store)
        self.ipq = IpqRepository(store)
        self.sources = SourcesRepository(store)
        self.events = EventsRepository(store)
        self.decisions = DecisionsRepository(store)
        self.export_state = ExportStateRepository(store)
        self.policy = PolicyStateRepository(store)
        self.probe_samples = ProbeSamplesRepository(store)
