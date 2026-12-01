// The correlation store: database gernas_correlation, container correlation, partition key /businessTransactionId (or FAB's /correlation_id — the API stores the business transaction id in whichever it is),
// TTL 90 days, keys disabled (Entra only), no public access. The account itself is provisioned by DevOps (aznpcsmdbaura003).
@description('Partition key path. The Correlation API writes the business transaction id into this property, so either value keeps one transaction in one partition.')
@allowed(['/businessTransactionId', '/correlation_id'])
param partitionKeyPath string = '/businessTransactionId'
param accountName string = 'aznpcsmdbaura003'
param ttlDays int = 90

resource account 'Microsoft.DocumentDB/databaseAccounts@2024-05-15' existing = {
  name: accountName
}

resource database 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases@2024-05-15' = {
  parent: account
  name: 'gernas_correlation'
  properties: { resource: { id: 'gernas_correlation' }, options: { throughput: 400 } }
}

resource container 'Microsoft.DocumentDB/databaseAccounts/sqlDatabases/containers@2024-05-15' = {
  parent: database
  name: 'correlation'
  properties: {
    resource: {
      id: 'correlation'
      partitionKey: { paths: [partitionKeyPath], kind: 'Hash' }
      defaultTtl: ttlDays * 86400
      indexingPolicy: { indexingMode: 'consistent', includedPaths: [{ path: '/*' }] }
    }
  }
}
